"""
Private user-to-user messaging — fully internal to the platform.

A message only ever travels between two Vanta accounts. On the way in it is
passed through a content filter that rewrites known scam/spam/abuse words,
so recipients never see the raw offending text. Users can block each other
(blocked senders are rejected server-side) and file moderation reports that
admins can inspect.

No message is ever routed to an external address, inbox or protocol — the
same "internal only" rule that governs coin transfers.
"""
from datetime import datetime

from sqlalchemy.orm import Session

from . import models

# Simple content filter — cheap, deterministic, works offline. Admin
# moderation tools (reports review) feed into the same pipeline.
MODERATED_PATTERNS = {
    "secret account": "private account",
    "send me": "contact me",
    "sincere transfer": "platform transfer",
    "send money": "transfer",
    "wire transfer": "bank transfer",
    "western union": "payment service",
    "moneygram": "payment service",
    "bit.ly": "short link",
    "scam": "phishing",
    "fuck": "f***",
    "shit": "s***",
    "bastard": "b*****d",
    "idiot": "i***t",
    "stupid": "s****d",
    "transfer fee": "fee",
    "account freeze": "account hold",
}

MODERATED_WORDS = {
    "westunion", "moneygram", "bit.ly", "transferfee", "sinceretransfer",
    "fuckyou", "fcuk", "scam", "phish", "ponzi", "pyramid",
}


class MessageError(Exception):
    pass


def _filter_body(body: str) -> tuple[str, bool]:
    """Returns (filtered_body, was_rewritten). Replaces whole or partial
    |pattern| matches and normalizes tricky spellings before scanning."""
    lowered = body.lower()
    text = body

    for bad, good in MODERATED_PATTERNS.items():
        if bad in lowered:
            text = text.replace(bad, good)
            lowered = text.lower()

    compact = "".join(ch for ch in lowered if ch.isalnum())
    rewritten = text != body
    for word in MODERATED_WORDS:
        if word in compact:
            rewritten = True
    if rewritten:
        # Second pass normalizes any remaining obviously-hostile fragments.
        for bad, good in MODERATED_PATTERNS.items():
            text = text.replace(bad, good)
    return text, rewritten


def is_blocked(db: Session, a_id: str, b_id: str) -> bool:
    return (
        db.query(models.UserBlock).filter_by(blocker_id=a_id, blocked_id=b_id).first()
        is not None
    )


def send_message(db: Session, sender_id: str, recipient_id: str, body: str) -> models.DirectMessage:
    if not body or not body.strip():
        raise MessageError("Message is empty")
    if len(body) > 500:
        raise MessageError("Messages are limited to 500 characters")
    if sender_id == recipient_id:
        raise MessageError("You cannot message yourself")

    sender = db.query(models.User).filter_by(id=sender_id).first()
    recipient = db.query(models.User).filter_by(id=recipient_id).first()
    if not sender or not recipient:
        raise MessageError("User not found")

    if is_blocked(db, sender_id, recipient_id):
        raise MessageError("You have blocked this user — unblock them before messaging")
    if is_blocked(db, recipient_id, sender_id):
        raise MessageError("You can't message this user right now")

    filtered, moderated = _filter_body(body.strip())
    msg = models.DirectMessage(
        sender_id=sender_id,
        recipient_id=recipient_id,
        body=filtered,
        moderated=moderated,
    )
    db.add(msg)
    db.commit()
    db.refresh(msg)
    return msg


def _user_public(user: models.User) -> dict:
    return {"id": user.id, "email": user.email, "label": user.label}


def conversations(db: Session, user_id: str) -> list:
    """One entry per other user the current user has a thread with, sorted
    by most recent message, including the last body and unread count."""
    mine = (
        db.query(models.DirectMessage)
        .filter((models.DirectMessage.sender_id == user_id) | (models.DirectMessage.recipient_id == user_id))
        .order_by(models.DirectMessage.created_at.desc())
        .all()
    )

    by_other = {}
    for m in mine:
        other_id = m.recipient_id if m.sender_id == user_id else m.sender_id
        entry = by_other.setdefault(
            other_id,
            {"last": m, "unread": 0},
        )
        if m.recipient_id == user_id and not m.is_read:
            entry["unread"] += 1

    out = []
    for other_id, entry in by_other.items():
        other = db.query(models.User).filter_by(id=other_id).first()
        if not other:
            continue
        out.append({
            "user_id": other.id,
            "email": other.email,
            "label": other.label,
            "last_message": entry["last"].body,
            "last_message_at": entry["last"].created_at,
            "unread_count": entry["unread"],
        })
    out.sort(key=lambda c: c["last_message_at"] or datetime.min, reverse=True)
    return out


def messages(db: Session, user_id: str, other_id: str, limit: int = 200) -> list:
    other = db.query(models.User).filter_by(id=other_id).first()
    if not other:
        raise MessageError("User not found")

    rows = (
        db.query(models.DirectMessage)
        .filter(
            (
                (models.DirectMessage.sender_id == user_id)
                & (models.DirectMessage.recipient_id == other_id)
            )
            | (
                (models.DirectMessage.sender_id == other_id)
                & (models.DirectMessage.recipient_id == user_id)
            )
        )
        .order_by(models.DirectMessage.created_at.asc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": m.id,
            "sender_id": m.sender_id,
            "sender_email": m.sender.email,
            "sender_label": m.sender.label,
            "body": m.body,
            "is_read": m.is_read,
            "moderated": m.moderated,
            "created_at": m.created_at,
        }
        for m in rows
    ]


def mark_read(db: Session, user_id: str, other_id: str):
    rows = (
        db.query(models.DirectMessage)
        .filter(
            models.DirectMessage.sender_id == other_id,
            models.DirectMessage.recipient_id == user_id,
            models.DirectMessage.is_read.is_(False),
        )
        .all()
    )
    for m in rows:
        m.is_read = True
    if rows:
        db.commit()
    return len(rows)


def block_user(db: Session, blocker_id: str, blocked_id: str):
    if blocker_id == blocked_id:
        raise MessageError("You cannot block yourself")
    target = db.query(models.User).filter_by(id=blocked_id).first()
    if not target:
        raise MessageError("User not found")
    existing = db.query(models.UserBlock).filter_by(blocker_id=blocker_id, blocked_id=blocked_id).first()
    if existing:
        return False
    db.add(models.UserBlock(blocker_id=blocker_id, blocked_id=blocked_id))
    db.commit()
    return True


def unblock_user(db: Session, blocker_id: str, blocked_id: str) -> bool:
    row = db.query(models.UserBlock).filter_by(blocker_id=blocker_id, blocked_id=blocked_id).first()
    if not row:
        return False
    db.delete(row)
    db.commit()
    return True


def blocked_users(db: Session, user_id: str) -> list:
    rows = db.query(models.UserBlock).filter_by(blocker_id=user_id).all()
    out = []
    for r in rows:
        u = db.query(models.User).filter_by(id=r.blocked_id).first()
        if u:
            out.append(_user_public(u))
    return out


def report_user(
    db: Session,
    reporter_id: str,
    reported_user_id: str,
    reason: str,
    message_id: str = None,
    details: str = None,
) -> models.Report:
    if reporter_id == reported_user_id:
        raise MessageError("You cannot report yourself")
    reason_val = reason.upper()
    try:
        reason_enum = models.ReportReason[reason_val]
    except KeyError:
        raise MessageError("Invalid report reason")
    target = db.query(models.User).filter_by(id=reported_user_id).first()
    if not target:
        raise MessageError("User not found")
    rep = models.Report(
        reporter_id=reporter_id,
        reported_user_id=reported_user_id,
        message_id=message_id,
        reason=reason_enum,
        details=(details or "").strip() or None,
    )
    db.add(rep)
    db.commit()
    db.refresh(rep)
    return rep


def open_reports(db: Session) -> list:
    """Admin tool — every unresolved moderation report, newest first."""
    rows = (
        db.query(models.Report)
        .filter(models.Report.resolved.is_(False))
        .order_by(models.Report.created_at.desc())
        .limit(200)
        .all()
    )
    out = []
    for r in rows:
        reporter = db.query(models.User).filter_by(id=r.reporter_id).first()
        reported = db.query(models.User).filter_by(id=r.reported_user_id).first()
        out.append({
            "id": r.id,
            "reporter_email": reporter.email if reporter else "?",
            "reported_user_email": reported.email if reported else "?",
            "reason": r.reason.value if hasattr(r.reason, "value") else r.reason,
            "details": r.details,
            "created_at": r.created_at,
        })
    return out


def resolve_report(db: Session, report_id: str) -> bool:
    row = db.query(models.Report).filter_by(id=report_id).first()
    if not row:
        return False
    row.resolved = True
    db.commit()
    return True


# =============================================================================
# Direct Support Chat (Any client or visitor <-> Admin)
# =============================================================================

def _sanitize_guest_id(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = "".join(ch for ch in str(raw).strip() if ch.isalnum() or ch in ("-", "_"))
    if len(cleaned) < 6:
        return None
    return cleaned[:64]


def _support_msg_dict(m: models.SupportMessage) -> dict:
    return {
        "id": m.id,
        "thread_id": m.thread_id,
        "user_id": m.user_id,
        "sender_role": m.sender_role,
        "sender_label": m.sender_label or ("Admin" if m.sender_role == "ADMIN" else (m.guest_name or "Client")),
        "body": m.body,
        "is_read_by_admin": bool(m.is_read_by_admin),
        "is_read_by_client": bool(m.is_read_by_client),
        "created_at": m.created_at,
    }


def _resolve_support_identity(
    db: Session,
    user_id: str | None,
    guest_id: str | None,
    guest_name: str | None = None,
) -> tuple[str, models.User | None, str, bool]:
    """Resolves either a logged-in user or a guest visitor into a stable
    `(thread_id, user_or_None, display_name, is_guest)` tuple."""
    if user_id:
        user = db.query(models.User).filter_by(id=user_id).first()
        if user:
            label = (user.label or "").strip() or (user.email.split("@")[0] if user.email else "Client")
            return f"user:{user.id}", user, label, False

    gid = _sanitize_guest_id(guest_id)
    if not gid:
        raise MessageError("Missing chat session identifier")
    gname = (guest_name or "").strip()[:60] or f"Guest #{gid[-4:].upper()}"
    return f"guest:{gid}", None, gname, True


def get_client_support_thread(
    db: Session,
    user_id: str | None,
    guest_id: str | None = None,
) -> dict:
    thread_id, user, display_name, is_guest = _resolve_support_identity(db, user_id, guest_id)
    rows = (
        db.query(models.SupportMessage)
        .filter(models.SupportMessage.thread_id == thread_id)
        .order_by(models.SupportMessage.created_at.asc())
        .limit(300)
        .all()
    )
    changed = False
    for m in rows:
        if m.sender_role == "ADMIN" and not m.is_read_by_client:
            m.is_read_by_client = True
            changed = True
    if changed:
        db.commit()

    # Keep the latest non-empty guest name if the guest introduced themselves earlier.
    if is_guest:
        for m in reversed(rows):
            if m.guest_name and m.guest_name.strip():
                display_name = m.guest_name.strip()
                break

    return {
        "thread_id": thread_id,
        "is_guest": is_guest,
        "display_name": display_name,
        "email": user.email if user else None,
        "messages": [_support_msg_dict(m) for m in rows],
    }


def send_client_support_message(
    db: Session,
    user_id: str | None,
    guest_id: str | None,
    guest_name: str | None,
    body: str,
) -> dict:
    text = (body or "").strip()
    if not text:
        raise MessageError("Message is empty")
    if len(text) > 1000:
        raise MessageError("Messages are limited to 1000 characters")

    thread_id, user, display_name, is_guest = _resolve_support_identity(
        db, user_id, guest_id, guest_name
    )
    clean_guest_name = None
    if is_guest:
        clean_guest_name = (guest_name or "").strip()[:60] or None
        if not clean_guest_name:
            prev = (
                db.query(models.SupportMessage)
                .filter(
                    models.SupportMessage.thread_id == thread_id,
                    models.SupportMessage.guest_name.isnot(None),
                )
                .order_by(models.SupportMessage.created_at.desc())
                .first()
            )
            if prev and prev.guest_name:
                clean_guest_name = prev.guest_name
                display_name = prev.guest_name

    msg = models.SupportMessage(
        thread_id=thread_id,
        user_id=user.id if user else None,
        guest_name=clean_guest_name,
        sender_role="CLIENT",
        sender_label=user.email if user else (clean_guest_name or display_name),
        body=text,
        is_read_by_admin=False,
        is_read_by_client=True,
    )
    db.add(msg)
    db.commit()
    db.refresh(msg)
    return _support_msg_dict(msg)


def admin_list_support_threads(db: Session, q: str | None = None) -> dict:
    """Every client/visitor support conversation, newest activity first,
    with unread counts for the Admin inbox."""
    rows = (
        db.query(models.SupportMessage)
        .order_by(models.SupportMessage.created_at.desc())
        .all()
    )
    by_thread: dict[str, dict] = {}
    user_ids: set[str] = set()
    for m in rows:
        entry = by_thread.get(m.thread_id)
        if entry is None:
            entry = {
                "thread_id": m.thread_id,
                "user_id": m.user_id,
                "guest_name": m.guest_name,
                "last": m,
                "unread": 0,
                "count": 0,
            }
            by_thread[m.thread_id] = entry
        if not entry["user_id"] and m.user_id:
            entry["user_id"] = m.user_id
        if not entry["guest_name"] and m.guest_name:
            entry["guest_name"] = m.guest_name
        entry["count"] += 1
        if m.sender_role == "CLIENT" and not m.is_read_by_admin:
            entry["unread"] += 1
        if m.user_id:
            user_ids.add(m.user_id)

    users_map: dict[str, models.User] = {}
    if user_ids:
        for u in db.query(models.User).filter(models.User.id.in_(list(user_ids))).all():
            users_map[u.id] = u

    needle = (q or "").strip().lower()
    threads = []
    total_unread = 0
    for tid, entry in by_thread.items():
        u = users_map.get(entry["user_id"]) if entry["user_id"] else None
        is_guest = u is None
        email = u.email if u else None
        if u:
            name = (u.label or "").strip() or (u.email.split("@")[0] if u.email else "Client")
        else:
            suffix = tid.split(":", 1)[-1][-4:].upper() if ":" in tid else tid[-4:].upper()
            name = (entry["guest_name"] or "").strip() or f"Guest #{suffix}"

        total_unread += entry["unread"]
        if needle:
            hay = f"{name} {email or ''} {entry['last'].body or ''}".lower()
            if needle not in hay:
                continue

        threads.append({
            "thread_id": tid,
            "user_id": u.id if u else None,
            "display_name": name,
            "email": email,
            "is_guest": is_guest,
            "last_message": entry["last"].body,
            "last_sender_role": entry["last"].sender_role,
            "last_message_at": entry["last"].created_at,
            "unread_count": entry["unread"],
            "message_count": entry["count"],
        })

    threads.sort(key=lambda t: t["last_message_at"] or datetime.min, reverse=True)
    return {"threads": threads, "total_unread": total_unread}


def admin_get_support_thread(db: Session, thread_id: str) -> dict:
    tid = (thread_id or "").strip()
    if not tid:
        raise MessageError("Thread not found")
    rows = (
        db.query(models.SupportMessage)
        .filter(models.SupportMessage.thread_id == tid)
        .order_by(models.SupportMessage.created_at.asc())
        .limit(400)
        .all()
    )
    changed = False
    user_id = None
    guest_name = None
    for m in rows:
        if m.sender_role == "CLIENT" and not m.is_read_by_admin:
            m.is_read_by_admin = True
            changed = True
        if m.user_id and not user_id:
            user_id = m.user_id
        if m.guest_name:
            guest_name = m.guest_name
    if changed:
        db.commit()

    if not user_id and tid.startswith("user:"):
        user_id = tid[len("user:"):]
    u = db.query(models.User).filter_by(id=user_id).first() if user_id else None
    is_guest = u is None
    if u:
        name = (u.label or "").strip() or (u.email.split("@")[0] if u.email else "Client")
    else:
        suffix = tid.split(":", 1)[-1][-4:].upper() if ":" in tid else tid[-4:].upper()
        name = (guest_name or "").strip() or f"Guest #{suffix}"

    return {
        "thread_id": tid,
        "user_id": u.id if u else None,
        "display_name": name,
        "email": u.email if u else None,
        "is_guest": is_guest,
        "messages": [_support_msg_dict(m) for m in rows],
    }


def admin_reply_support_thread(
    db: Session,
    thread_id: str,
    admin_user_id: str | None,
    body: str,
) -> dict:
    tid = (thread_id or "").strip()
    if not tid:
        raise MessageError("Thread not found")
    text = (body or "").strip()
    if not text:
        raise MessageError("Reply is empty")
    if len(text) > 1000:
        raise MessageError("Messages are limited to 1000 characters")

    # Resolve target client user_id / guest_name from existing thread or thread_id prefix.
    existing = (
        db.query(models.SupportMessage)
        .filter(models.SupportMessage.thread_id == tid)
        .order_by(models.SupportMessage.created_at.desc())
        .first()
    )
    target_user_id = existing.user_id if existing else (tid[len("user:"):] if tid.startswith("user:") else None)
    target_guest_name = existing.guest_name if existing else None

    admin_label = "Support Admin"
    if admin_user_id:
        admin = db.query(models.User).filter_by(id=admin_user_id).first()
        if admin and (admin.label or "").strip():
            admin_label = admin.label.strip()

    # Mark any unread client messages in this thread as read when admin replies.
    db.query(models.SupportMessage).filter(
        models.SupportMessage.thread_id == tid,
        models.SupportMessage.sender_role == "CLIENT",
        models.SupportMessage.is_read_by_admin.is_(False),
    ).update({"is_read_by_admin": True})

    msg = models.SupportMessage(
        thread_id=tid,
        user_id=target_user_id,
        guest_name=target_guest_name,
        sender_role="ADMIN",
        sender_label=admin_label,
        body=text,
        is_read_by_admin=True,
        is_read_by_client=False,
    )
    db.add(msg)
    db.commit()
    db.refresh(msg)
    return _support_msg_dict(msg)