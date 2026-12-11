from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from .. import schemas, message_service, models
from ..database import get_db
from ..auth import get_current_user_id, get_optional_user_id, require_admin

router = APIRouter(prefix="/api/messages", tags=["messages"])


# =============================================================================
# Direct Support Chat (ANY client or guest <-> Admin)
# Declared BEFORE /{other_id} so static /support/* paths always match first.
# =============================================================================

@router.get("/support/thread")
def support_client_thread(
    guest_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user_id: str | None = Depends(get_optional_user_id),
):
    try:
        return message_service.get_client_support_thread(db, user_id, guest_id)
    except message_service.MessageError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/support/send")
def support_client_send(
    payload: schemas.SupportMessageSendRequest,
    db: Session = Depends(get_db),
    user_id: str | None = Depends(get_optional_user_id),
):
    try:
        return message_service.send_client_support_message(
            db, user_id, payload.guest_id, payload.guest_name, payload.body
        )
    except message_service.MessageError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/support/admin/threads")
def support_admin_threads(
    q: str | None = Query(default=None),
    _admin: bool = Depends(require_admin),
    db: Session = Depends(get_db),
):
    return message_service.admin_list_support_threads(db, q=q)


@router.get("/support/admin/threads/{thread_id}")
def support_admin_thread(
    thread_id: str,
    _admin: bool = Depends(require_admin),
    db: Session = Depends(get_db),
):
    try:
        return message_service.admin_get_support_thread(db, thread_id)
    except message_service.MessageError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/support/admin/threads/{thread_id}/reply")
def support_admin_reply(
    thread_id: str,
    payload: schemas.SupportAdminReplyRequest,
    _admin: bool = Depends(require_admin),
    admin_user_id: str | None = Depends(get_optional_user_id),
    db: Session = Depends(get_db),
):
    try:
        return message_service.admin_reply_support_thread(db, thread_id, admin_user_id, payload.body)
    except message_service.MessageError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/alerts", response_model=list[schemas.BroadcastAlertOut])
def list_broadcast_alerts(
    limit: int = Query(default=30, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Return active admin broadcast alerts for all users, newest first."""
    return (
        db.query(models.BroadcastAlert)
        .filter(models.BroadcastAlert.is_active.is_(True))
        .order_by(models.BroadcastAlert.created_at.desc())
        .limit(limit)
        .all()
    )


@router.get("/conversations")
def conversations(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    return message_service.conversations(db, user_id)


@router.get("/{other_id}")
def thread_messages(other_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    try:
        return message_service.messages(db, user_id, other_id)
    except message_service.MessageError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("", response_model=schemas.MessageOut)
def send(payload: schemas.MessageSendRequest, db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    try:
        msg = message_service.send_message(db, user_id, payload.recipient_id, payload.body)
    except message_service.MessageError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return schemas.MessageOut(
        id=msg.id, sender_id=msg.sender_id, sender_email=msg.sender.email,
        sender_label=msg.sender.label, body=msg.body, is_read=msg.is_read,
        moderated=msg.moderated, created_at=msg.created_at,
    )


@router.post("/{other_id}/read")
def mark_thread_read(other_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    count = message_service.mark_read(db, user_id, other_id)
    return {"marked_read": count}


@router.post("/block")
def block_user(payload: schemas.BlockRequest, db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    try:
        created = message_service.block_user(db, user_id, payload.user_id)
    except message_service.MessageError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"blocked": payload.user_id, "created": created}


@router.delete("/block/{user_id}")
def unblock_user(user_id: str, db: Session = Depends(get_db), blocker_id: str = Depends(get_current_user_id)):
    removed = message_service.unblock_user(db, blocker_id, user_id)
    return {"unblocked": user_id, "removed": removed}


@router.get("/blocked/list")
def list_blocked(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    return message_service.blocked_users(db, user_id)


@router.post("/report")
def report_user(payload: schemas.ReportRequest, db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    try:
        rep = message_service.report_user(
            db, user_id, payload.reported_user_id, payload.reason,
            payload.message_id, payload.details,
        )
    except message_service.MessageError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"id": rep.id, "reason": rep.reason.value if hasattr(rep.reason, "value") else rep.reason}


@router.get("/admin/reports")
def admin_reports(_admin: bool = Depends(require_admin)):
    from ..database import SessionLocal
    db = SessionLocal()
    try:
        return message_service.open_reports(db)
    finally:
        db.close()


@router.post("/admin/reports/{report_id}/resolve")
def admin_resolve_report(report_id: str, _admin: bool = Depends(require_admin)):
    from ..database import SessionLocal
    db = SessionLocal()
    try:
        ok = message_service.resolve_report(db, report_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Report not found")
        return {"resolved": report_id}
    finally:
        db.close()