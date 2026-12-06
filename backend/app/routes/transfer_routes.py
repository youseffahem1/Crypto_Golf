from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import schemas, transfer_service, models, auth, email_service
from ..database import get_db
from ..auth import get_current_user_id

router = APIRouter(prefix="/api/transfer", tags=["transfer"])


@router.post("", response_model=schemas.TransferOut)
def create_transfer(
    payload: schemas.TransferRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    recipient = (payload.recipient_id or payload.recipient_email or "").strip()
    if not recipient:
        raise HTTPException(status_code=400, detail="Enter the recipient Wallet ID")
    if payload.pin is not None:
        user = db.query(models.User).filter_by(id=user_id).first()
        if user and user.pin_hash:
            err = auth.check_wallet_pin(user_id, payload.pin, user.pin_hash)
            if err:
                raise HTTPException(status_code=400, detail=err)
    try:
        tx = transfer_service.execute_transfer(
            db, user_id, recipient, payload.symbol, payload.amount, payload.note,
            source=payload.source,
        )
    except transfer_service.TransferError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if tx.recipient and tx.recipient.email:
        sender_display = (
            (tx.sender.label or "").strip()
            or tx.sender.email
            if tx.sender
            else "Another user"
        )
        background_tasks.add_task(
            email_service.send_transfer_received_email,
            recipient_email=tx.recipient.email,
            recipient_name=(tx.recipient.label or "").strip() or None,
            sender_display=sender_display,
            symbol=tx.symbol,
            amount=tx.amount,
            note=tx.note,
        )

    return schemas.TransferOut(
        id=tx.id, symbol=tx.symbol, amount=tx.amount, note=tx.note,
        status=tx.status.value if hasattr(tx.status, "value") else tx.status,
        created_at=tx.created_at,
    )


@router.get("/history")
def history(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    return transfer_service.transfer_history(db, user_id)