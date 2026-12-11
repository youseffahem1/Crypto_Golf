import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import schemas, models, tron_service, config, email_service
from ..database import get_db
from ..auth import hash_password, verify_password, create_access_token, get_current_user_id

router = APIRouter(prefix="/api/auth", tags=["auth"])

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_OTP_TTL_MINUTES = 10
_OTP_RESEND_COOLDOWN_SECONDS = 45
_OTP_MAX_ATTEMPTS = 5


def _hash_otp(email: str, code: str) -> str:
    msg = f"{email.strip().lower()}:{code.strip()}".encode("utf-8")
    key = config.APP_SECRET_KEY.encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


_PHONE_STRIP_RE = re.compile(r"[\s\-().]")
_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def normalize_whatsapp(raw: str, country: str | None = None) -> tuple[str, str | None]:
    """Return (E.164 number, ISO-2 country) or raise HTTP 400.

    Accepts "+966 50 123 4567", "00966501234567" etc. The client always sends
    the full number with its dial code, so we only clean and validate here:
    E.164 allows at most 15 digits after the "+", and we require at least 7."""
    value = _PHONE_STRIP_RE.sub("", (raw or "").strip())
    if value.startswith("00"):
        value = "+" + value[2:]
    if not value.startswith("+"):
        value = "+" + value
    if not _E164_RE.match(value):
        raise HTTPException(status_code=400, detail="Enter a valid WhatsApp number with country code")
    cc = (country or "").strip().upper()
    cc = cc if re.fullmatch(r"[A-Z]{2}", cc) else None
    return value, cc


def _ensure_wallet_id(db: Session, user: models.User) -> models.User:
    if user and not user.wallet_id:
        for _ in range(10):
            cand = models.gen_wallet_id()
            if not db.query(models.User).filter_by(wallet_id=cand).first():
                user.wallet_id = cand
                db.commit()
                db.refresh(user)
                break
    return user


@router.post("/signup/send-code")
def send_signup_code(payload: schemas.SendSignupCodeRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")

    existing = db.query(models.User).filter_by(email=email).first()
    if existing:
        raise HTTPException(status_code=400, detail="An account with this email already exists")

    if not email_service.is_email_configured():
        raise HTTPException(status_code=503, detail="Email verification is not configured on the server")

    now = datetime.utcnow()
    latest = (
        db.query(models.EmailVerificationCode)
        .filter_by(email=email, used=False)
        .order_by(models.EmailVerificationCode.created_at.desc())
        .first()
    )
    if latest and latest.created_at and (now - latest.created_at).total_seconds() < _OTP_RESEND_COOLDOWN_SECONDS:
        wait = int(_OTP_RESEND_COOLDOWN_SECONDS - (now - latest.created_at).total_seconds()) + 1
        raise HTTPException(status_code=429, detail=f"Please wait {wait}s before requesting a new code")

    # Invalidate any older unused codes for this email
    db.query(models.EmailVerificationCode).filter_by(email=email, used=False).update({"used": True})

    code = f"{secrets.randbelow(900000) + 100000}"
    record = models.EmailVerificationCode(
        email=email,
        code_hash=_hash_otp(email, code),
        attempts=0,
        used=False,
        expires_at=now + timedelta(minutes=_OTP_TTL_MINUTES),
    )
    db.add(record)
    db.commit()

    sent = email_service.send_verification_code_email(email, code, expires_minutes=_OTP_TTL_MINUTES)
    if not sent:
        record.used = True
        db.commit()
        reason = email_service.get_last_email_error()
        detail = (
            f"Could not send verification email ({reason})"
            if reason
            else "Could not send verification email right now. Please check your email and try again."
        )
        raise HTTPException(status_code=502, detail=detail)

    return {"ok": True, "message": "Verification code sent", "expires_in_seconds": _OTP_TTL_MINUTES * 60}


@router.post("/signup", response_model=schemas.TokenOut)
def signup(payload: schemas.SignupRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")

    existing = db.query(models.User).filter_by(email=email).first()
    if existing:
        raise HTTPException(status_code=400, detail="An account with this email already exists")

    wa_number, wa_country = normalize_whatsapp(payload.whatsapp_number, payload.whatsapp_country)

    code = (payload.code or "").strip()
    now = datetime.utcnow()
    record = (
        db.query(models.EmailVerificationCode)
        .filter_by(email=email, used=False)
        .order_by(models.EmailVerificationCode.created_at.desc())
        .first()
    )
    if not record or record.expires_at < now:
        raise HTTPException(status_code=400, detail="Verification code expired or not requested. Please request a new code.")

    if record.attempts >= _OTP_MAX_ATTEMPTS:
        record.used = True
        db.commit()
        raise HTTPException(status_code=400, detail="Too many incorrect attempts. Please request a new code.")

    if not hmac.compare_digest(_hash_otp(email, code), record.code_hash):
        record.attempts += 1
        db.commit()
        raise HTTPException(status_code=400, detail="Invalid verification code")

    record.used = True

    wid = models.gen_wallet_id()
    while db.query(models.User).filter_by(wallet_id=wid).first():
        wid = models.gen_wallet_id()

    user = models.User(
        email=email, wallet_id=wid, password_hash=hash_password(payload.password), label=payload.label,
        whatsapp_number=wa_number, whatsapp_country=wa_country,
        whatsapp_source="SIGNUP", whatsapp_updated_at=now,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    # Every user gets a real Nile-testnet deposit address the moment they sign up.
    addr = tron_service.generate_deposit_address()
    db.add(models.DepositAddress(user_id=user.id, address=addr["address"], private_key_hex=addr["private_key_hex"]))
    db.commit()

    token = create_access_token(user.id)
    return schemas.TokenOut(access_token=token, user=user)


@router.post("/login", response_model=schemas.TokenOut)
def login(payload: schemas.LoginRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    user = db.query(models.User).filter_by(email=email).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Incorrect email or password")
    _ensure_wallet_id(db, user)

    token = create_access_token(user.id)
    return schemas.TokenOut(access_token=token, user=user)


@router.get("/me", response_model=schemas.UserOut)
def me(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    user = db.query(models.User).filter_by(id=user_id).first()
    return _ensure_wallet_id(db, user)


@router.post("/whatsapp", response_model=schemas.UserOut)
def update_whatsapp(
    payload: schemas.WhatsAppUpdateRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    """Save / change the signed-in user's WhatsApp number. Existing
    subscribers who add it here are flagged as UPDATE for the admin panel;
    accounts that registered with a number keep their SIGNUP flag."""
    user = db.query(models.User).filter_by(id=user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")
    number, country = normalize_whatsapp(payload.whatsapp_number, payload.whatsapp_country)
    user.whatsapp_number = number
    user.whatsapp_country = country
    if user.whatsapp_source != "SIGNUP":
        user.whatsapp_source = "UPDATE"
    user.whatsapp_updated_at = datetime.utcnow()
    db.commit()
    db.refresh(user)
    return user


@router.post("/change-password")
def change_password(
    payload: schemas.ChangePasswordRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    """Change the signed-in user's account password after verifying the
    current password."""
    user = db.query(models.User).filter_by(id=user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if payload.new_password == payload.current_password:
        raise HTTPException(status_code=400, detail="New password must be different from current password")
    user.password_hash = hash_password(payload.new_password)
    db.commit()
    return {"ok": True, "message": "Password updated successfully"}
