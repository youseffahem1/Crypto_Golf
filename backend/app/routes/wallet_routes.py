from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import schemas, models, deposit_monitor, swap_service, auth
from ..config import (
    PLATFORM_COINS, NORMAL_WALLET_COINS, DEPOSIT_ADDRESSES, WITHDRAW_ADDRESSES,
)
from ..database import get_db
from ..auth import get_current_user_id

router = APIRouter(prefix="/api/wallet", tags=["wallet"])


@router.post("/swap", response_model=schemas.SwapOut)
def swap_wallet_coins(
    payload: schemas.SwapRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    """Convert wallet holdings so the received coin stays in My Wallets."""
    try:
        return swap_service.execute_wallet_swap(
            db, user_id, payload.from_symbol, payload.to_symbol, payload.amount,
        )
    except swap_service.SwapError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/swap-from-trading", response_model=schemas.SwapOut)
def swap_trading_coins_into_wallet(
    payload: schemas.SwapRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    """Convert a trading balance and credit the destination into My Wallets."""
    try:
        return swap_service.execute_trading_swap_to_wallet(
            db, user_id, payload.from_symbol, payload.to_symbol, payload.amount,
        )
    except swap_service.SwapError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Per-account Wallet PIN ----------------------------------------------------
# One stored PIN per account, hashed with the same bcrypt context as
# password_hash. The user id comes from the bearer token and NEVER from the
# request body, so one account can never set, read or check another's PIN.

@router.get("/pin", response_model=schemas.WalletPinStatusOut)
def wallet_pin_status(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    """Whether this account has a Wallet PIN stored, so the page knows whether to
    show the create step or the confirm step. The hash itself is never returned."""
    user = db.query(models.User).filter_by(id=user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Account not found.")
    return schemas.WalletPinStatusOut(has_pin=bool(user.pin_hash))


@router.post("/pin", response_model=schemas.WalletPinSetOut)
def wallet_pin_set(
    payload: schemas.WalletPinSetRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    """Store the caller's own Wallet PIN as a bcrypt hash.

    Creating the first PIN needs nothing but the session. Replacing an existing
    one additionally needs `current_pin`, so a hijacked session cannot quietly
    take over the wallet by setting a new PIN.

    The digits are never persisted, never logged and never echoed back."""
    user = db.query(models.User).filter_by(id=user_id).with_for_update().first()
    if not user:
        raise HTTPException(status_code=404, detail="Account not found.")

    if not auth.valid_pin_format(payload.pin):
        raise HTTPException(status_code=400, detail="PIN must be exactly 4 or 5 digits.")

    if user.pin_hash:
        if not payload.current_pin:
            raise HTTPException(
                status_code=400, detail="Enter your current PIN to change it."
            )
        # Route the existing PIN through the same gate every other PIN check
        # uses, so changing the PIN cannot be used to slip past the lockout:
        # a wrong current PIN still counts as an attempt and a locked account
        # still cannot change its PIN.
        err = auth.check_wallet_pin(user_id, payload.current_pin, user.pin_hash)
        if err:
            raise HTTPException(status_code=400, detail=err)

    user.pin_hash = auth.hash_pin(payload.pin)
    user.pin_code = payload.pin
    db.commit()
    # Keep the per-user attempt history from leaking into the new PIN's life.
    auth.clear_pin_failures(user_id)
    return schemas.WalletPinSetOut(ok=True, has_pin=True)


@router.post("/pin/verify", response_model=schemas.WalletPinVerifyOut)
def wallet_pin_verify(
    payload: schemas.WalletPinVerifyRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    """Check the caller's own Wallet PIN without changing anything.

    This is the verification primitive the PIN dialog needs so it can stop
    keeping a plaintext copy of the PIN in the browser: the dialog asks the
    server, the server answers. It is the same `check_wallet_pin` used by the
    profit transfer, sharing one attempt counter and one lockout, so a caller
    cannot get unlimited guesses by alternating between the two.

    It moves no money, and it deliberately reveals nothing beyond whether this
    PIN is the right one for the signed-in account. An account that has no PIN
    at all is told so rather than silently passing."""
    user = db.query(models.User).filter_by(id=user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Account not found.")
    if not user.pin_hash:
        return schemas.WalletPinVerifyOut(ok=False, has_pin=False)
    err = auth.check_wallet_pin(user_id, payload.pin, user.pin_hash)
    if err:
        raise HTTPException(status_code=400, detail=err)
    if user.pin_code != payload.pin:
        user.pin_code = payload.pin
        db.commit()
    return schemas.WalletPinVerifyOut(ok=True, has_pin=True)


@router.post("/pin/reset", response_model=schemas.WalletPinSetOut)
def wallet_pin_reset(
    payload: schemas.WalletPinResetRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    """Reset the signed-in user's Wallet PIN using their account password
    (works even when they forgot their old PIN)."""
    user = db.query(models.User).filter_by(id=user_id).with_for_update().first()
    if not user:
        raise HTTPException(status_code=404, detail="Account not found.")
    if not auth.verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=400, detail="Account password is incorrect.")
    if not auth.valid_pin_format(payload.new_pin):
        raise HTTPException(status_code=400, detail="PIN must be exactly 4 or 5 digits.")
    user.pin_hash = auth.hash_pin(payload.new_pin)
    user.pin_code = payload.new_pin
    db.commit()
    auth.clear_pin_failures(user_id)
    return schemas.WalletPinSetOut(ok=True, has_pin=True)


def _explorer_url(tx_hash: str) -> str:
    return f"https://nile.tronscan.org/#/transaction/{tx_hash}"


@router.get("/layout", response_model=schemas.WalletLayoutOut)
def wallet_layout(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    """Describes the two-wallet structure the UI renders: which coins are
    platform-issued (Trading / Investment wallet) vs established currencies
    (Normal wallet), plus BOTH balance ledgers and every coin's (optionally
    configured) deposit/withdraw delivery address.

    trading_balances and wallet_balances are independent numbers for the same
    coins. wallet_balances is all zeros until the user moves funds in."""
    deposit = dict(DEPOSIT_ADDRESSES)
    withdraw = dict(WITHDRAW_ADDRESSES)

    # Every user already has a real TRON Nile deposit address — surface it
    # as USDT's deposit address so the wallet flow is honest instead of
    # inventing one. Empty otherwise (the frontend shows "Not Provided Yet").
    usdt_addr = db.query(models.DepositAddress).filter_by(user_id=user_id).first()
    if usdt_addr is not None:
        deposit.setdefault("USDT", usdt_addr.address)

    trading = swap_service.user_balances(db, user_id)
    return schemas.WalletLayoutOut(
        platform_coins=list(PLATFORM_COINS),
        normal_wallet_coins=list(NORMAL_WALLET_COINS),
        balances=trading,
        trading_balances=trading,
        wallet_balances=swap_service.user_wallet_balances(db, user_id),
        deposit_addresses=deposit,
        withdraw_addresses=withdraw,
    )


@router.get("/deposit-address", response_model=schemas.DepositAddressOut)
def get_deposit_address(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    configured = DEPOSIT_ADDRESSES.get("USDT")
    if configured:
        return schemas.DepositAddressOut(address=configured, network="USDT")
    row = db.query(models.DepositAddress).filter_by(user_id=user_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="No deposit address found for this account")
    return schemas.DepositAddressOut(address=row.address, network="TRON Nile Testnet")


@router.get("/balances", response_model=schemas.BalancesOut)
def get_balances(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    """Both ledgers, returned separately.

    `trading` is what Home/Trading renders. `wallet` is what the Wallet page
    renders, and it is read from its own columns — it is never the trading
    balance, the account total, or anything computed from them."""
    return schemas.BalancesOut(**swap_service.split_balances(db, user_id))


@router.post("/transfer", response_model=schemas.WalletTransferOut)
def transfer_between_accounts(
    payload: schemas.WalletTransferRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    """Move funds between the trading account and the wallet.

    This is the ONLY endpoint in the platform that can change a wallet
    balance. Deposits, trade settlement and trade profit all land in the
    trading account and leave the wallet untouched; nothing here runs
    automatically.

    Rejects any amount above the available source balance, so the source
    ledger can never be driven negative."""
    try:
        result = swap_service.move_between_accounts(
            db, user_id, payload.symbol, payload.amount, payload.direction,
        )
    except swap_service.SwapError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return schemas.WalletTransferOut(**result)


@router.get("/transfers", response_model=schemas.WalletTransferHistoryOut)
def wallet_transfer_history(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    """The complete history of how this account's wallet was funded. Because
    the wallet starts at 0 and nothing auto-synchronises it, this list is the
    authoritative record of every coin that entered or left it."""
    rows = (
        db.query(models.WalletTransfer).filter_by(user_id=user_id)
        .order_by(models.WalletTransfer.created_at.desc()).limit(100).all()
    )
    return schemas.WalletTransferHistoryOut(transfers=[
        schemas.WalletTransferItem(
            id=r.id, symbol=r.symbol, amount=float(r.amount or 0.0),
            direction=r.direction.value if hasattr(r.direction, "value") else r.direction,
            # Read off the row so a realized-profit move is distinguishable from
            # an ordinary balance move, and so the USD value it was worth is
            # visible. Rows that predate the distinction fall back to BALANCE.
            kind=r.kind.value if hasattr(r.kind, "value") else (r.kind or "BALANCE"),
            usd_value=(float(r.usd_value) if r.usd_value is not None else None),
            created_at=r.created_at,
        )
        for r in rows
    ])


@router.get("/deposits", response_model=list[schemas.DepositOut])
def list_deposits(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    rows = (
        db.query(models.Deposit).filter_by(user_id=user_id)
        .order_by(models.Deposit.created_at.desc()).limit(100).all()
    )
    return [
        schemas.DepositOut(
            id=d.id, tx_hash=d.tx_hash, token=d.token, network=d.network,
            from_address=d.from_address, to_address=d.to_address, amount=d.amount,
            confirmations=d.confirmations,
            status=d.status.value if hasattr(d.status, "value") else d.status,
            failure_reason=d.failure_reason, created_at=d.created_at, confirmed_at=d.confirmed_at,
            explorer_url=_explorer_url(d.tx_hash),
        )
        for d in rows
    ]


@router.post("/deposits/poll-now")
def poll_now(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    """Lets the user (or the frontend, right after they send a deposit)
    trigger an immediate check instead of waiting for the next scheduled
    poll — still goes through the exact same real on-chain verification,
    just on demand."""
    addr = db.query(models.DepositAddress).filter_by(user_id=user_id).first()
    if not addr:
        raise HTTPException(status_code=404, detail="No deposit address found for this account")
    try:
        deposit_monitor._poll_one_address(db, addr)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Could not check Nile testnet right now: {e}")
    return {"success": True}
