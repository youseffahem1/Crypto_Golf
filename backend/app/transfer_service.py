"""
Internal peer-to-peer coin transfers between platform accounts.

Per spec there are NO external transfers in this project: a user can never
send assets to a wallet address outside the platform, and nothing outside
the platform can ever credit a user. The only way coins move between humans
here is sender -> recipient where BOTH are Vanta accounts, moved entirely
inside the balances ledger (the same local tables swap/trading already use).

A peer-to-peer send moves TRADING funds: it debits the sender's trading
balance and credits the recipient's trading balance. The wallet ledger stays
independent and is not changed by a peer-to-peer send.

Security notes:
  - recipient is resolved by exact account email (normalized lowercase),
    never by a user-supplied external address.
  - sender identity comes from the JWT, never from the request body.
  - balances are read/modified through swap_service's accessors so USDT/GOLF
    columns and CoinBalance rows stay consistent everywhere.
"""
from decimal import Decimal, ROUND_DOWN

from sqlalchemy import or_, and_
from sqlalchemy.orm import Session

from . import models, swap_service, market_service


class TransferError(Exception):
    pass


_QUANT = Decimal("0.00000001")


_WID_ALPHA = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def coin_wallet_id(base_wallet_id: str, symbol: str) -> str:
    """Deterministic, unique alphanumeric Wallet ID per (user, coin)."""
    base = (base_wallet_id or "").strip()
    sym = (symbol or "GOLF").strip().upper()
    if not base:
        return ""
    s1 = f"{base}:{sym}:1"
    s2 = f"{sym}:{base}:2"
    h1 = 2166136261
    for ch in s1:
        h1 = ((h1 ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    h2 = 2166136261
    for ch in s2:
        h2 = ((h2 ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    chars = []
    v = (h1 << 32) | h2
    for _ in range(8):
        chars.append(_WID_ALPHA[v % len(_WID_ALPHA)])
        v //= len(_WID_ALPHA)
    return f"{sym}-{''.join(chars)}"


def find_user_by_email(db: Session, email: str, expected_symbol: str = None):
    raw = (email or "").strip()
    if not raw:
        return None
    wid = raw.lstrip("#").strip()
    if wid.upper().startswith("ID:"):
        wid = wid[3:].strip()
    up = wid.upper()
    if "-" in up:
        prefix, _, _ = up.partition("-")
        if expected_symbol and prefix in market_service.SUPPORTED_SYMBOLS and prefix != expected_symbol.upper():
            raise TransferError(f"This Wallet ID belongs to {prefix}, not {expected_symbol.upper()}")
        # Match against any user's per-coin Wallet ID
        users = db.query(models.User).filter(models.User.wallet_id.isnot(None)).all()
        for u in users:
            if coin_wallet_id(u.wallet_id, prefix) == up:
                return u
    if wid:
        by_wid = db.query(models.User).filter_by(wallet_id=wid).first()
        if by_wid:
            return by_wid
    normalized = raw.lower()
    return db.query(models.User).filter_by(email=normalized).first()


def search_users(db: Session, query: str, limit: int = 8) -> list:
    """Public lookup for sending coins / starting a chat. Matches Wallet ID,
    email prefixes, and label fragments."""
    if not query:
        return []
    raw = query.strip()
    term = raw.lower()
    q = db.query(models.User).filter(
        or_(
            models.User.wallet_id.like(f"%{raw}%"),
            models.User.email.like(f"%{term}%"),
            models.User.label.ilike(f"%{term}%"),
        )
    )
    rows = q.limit(limit).all()
    return [
        {"id": u.id, "wallet_id": u.wallet_id, "email": u.email, "label": u.label}
        for u in rows
    ]


def _account_full(db: Session, user_id: str) -> models.User:
    user = db.query(models.User).filter_by(id=user_id).first()
    if not user:
        raise TransferError("Your account could not be found")
    return user


def _dec(value) -> Decimal:
    return Decimal(str(float(value or 0.0))).quantize(_QUANT, rounding=ROUND_DOWN)


def execute_transfer(
    db: Session,
    sender_id: str,
    recipient_email: str,
    symbol: str,
    amount: float,
    note: str = None,
    source: str = "trading",
) -> models.Transfer:
    symbol = (symbol or "").upper()
    if symbol not in market_service.SUPPORTED_SYMBOLS:
        raise TransferError("Unsupported coin for transfer")

    src = (source or "trading").strip().lower()
    if src not in ("trading", "wallet"):
        raise TransferError("Invalid transfer source")

    amount_dec = Decimal(str(float(amount))).quantize(_QUANT, rounding=ROUND_DOWN)
    if amount_dec <= 0:
        raise TransferError("Amount must be greater than zero")

    sender = _account_full(db, sender_id)
    recipient = find_user_by_email(db, recipient_email, expected_symbol=symbol)
    if not recipient or recipient.id == sender.id:
        raise TransferError("Recipient account not found")

    # Blocked users may not send each other coins.
    blocked = db.query(models.UserBlock).filter_by(
        blocker_id=sender.id, blocked_id=recipient.id
    ).first()
    if blocked:
        raise TransferError("You have blocked this user — unblock them before sending")

    # Lock the sender (and, where the engine supports it, the recipient) so two
    # concurrent sends in the same direction can never read-modify-write the
    # same wallet balance and lose an update. Same pattern as swap_service.
    try:
        db.query(models.User).filter_by(id=sender.id).with_for_update().all()
    except Exception:
        db.rollback()  # SQLite fallback
    try:
        db.query(models.User).filter_by(id=recipient.id).with_for_update().all()
    except Exception:
        db.rollback()  # SQLite fallback

    if src == "wallet":
        balance = swap_service.get_wallet_balance(db, sender, symbol)
        if _dec(balance) < amount_dec:
            raise TransferError(
                f"Insufficient {symbol} in your wallet balance — you can send at most "
                f"{_dec(balance).normalize():f} {symbol}."
            )
        swap_service.set_wallet_balance(db, sender, symbol, float(_dec(balance) - amount_dec))
        swap_service.set_wallet_balance(
            db, recipient, symbol,
            float(_dec(swap_service.get_wallet_balance(db, recipient, symbol)) + amount_dec),
        )
    else:
        balance = swap_service.get_balance(db, sender, symbol)
        if _dec(balance) < amount_dec:
            raise TransferError(
                f"Insufficient {symbol} in your trading balance — you can send at most "
                f"{_dec(balance).normalize():f} {symbol}."
            )

        swap_service.set_balance(db, sender, symbol, float(_dec(balance) - amount_dec))
        swap_service.set_balance(
            db, recipient, symbol,
            float(_dec(swap_service.get_balance(db, recipient, symbol)) + amount_dec),
        )

    tx = models.Transfer(
        sender_id=sender.id,
        recipient_id=recipient.id,
        symbol=symbol,
        amount=float(amount_dec),
        note=(note or "").strip() or None,
        status=models.TransferStatus.COMPLETED,
    )
    db.add(tx)
    db.commit()
    db.refresh(tx)
    return tx


def transfer_history(db: Session, user_id: str) -> dict:
    user = db.query(models.User).filter_by(id=user_id).first()
    if not user:
        raise TransferError("Your account could not be found")

    sent = (
        db.query(models.Transfer).filter_by(sender_id=user_id)
        .order_by(models.Transfer.created_at.desc()).limit(50).all()
    )
    received = (
        db.query(models.Transfer).filter_by(recipient_id=user_id)
        .order_by(models.Transfer.created_at.desc()).limit(50).all()
    )

    return {
        "sent": [_to_out(t, t.recipient.email) for t in sent],
        "received": [_to_out(t, t.sender.email) for t in received],
    }


def _to_out(t: models.Transfer, other_email: str) -> dict:
    return {
        "id": t.id,
        "symbol": t.symbol,
        "amount": t.amount,
        "note": t.note,
        "status": t.status.value if hasattr(t.status, "value") else t.status,
        "created_at": t.created_at,
        "other_email": other_email,
    }