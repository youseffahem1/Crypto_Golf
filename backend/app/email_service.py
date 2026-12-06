"""
Transactional email notifications via Brevo's HTTP API (free tier: 300/day).

Uses HTTPS via `httpx` so it works reliably on Render and other cloud hosts
without requiring outgoing SMTP ports. When `BREVO_API_KEY` or `EMAIL_FROM` is
unset, calls become safe no-ops so local dev and tests never fail.
"""
import html
import logging
from typing import Optional

import httpx

from . import config

logger = logging.getLogger(__name__)

BREVO_SEND_URL = "https://api.brevo.com/v3/smtp/email"


def is_email_configured() -> bool:
    return bool(config.BREVO_API_KEY and config.EMAIL_FROM)


def _format_amount(amount: float) -> str:
    formatted = f"{float(amount):.8f}".rstrip("0").rstrip(".")
    return formatted or "0"


def send_email(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: Optional[str] = None,
    to_name: Optional[str] = None,
) -> bool:
    """Send a single email through Brevo. Returns True on 2xx, False otherwise.
    Never raises so a mail outage can never break a coin transfer."""
    recipient = (to_email or "").strip()
    if not recipient or not is_email_configured():
        return False

    to_entry = {"email": recipient}
    if to_name and to_name.strip():
        to_entry["name"] = to_name.strip()

    payload = {
        "sender": {
            "name": config.EMAIL_FROM_NAME,
            "email": config.EMAIL_FROM,
        },
        "to": [to_entry],
        "subject": subject,
        "htmlContent": html_body,
    }
    if text_body:
        payload["textContent"] = text_body

    headers = {
        "accept": "application/json",
        "content-type": "application/json",
        "api-key": config.BREVO_API_KEY,
    }

    try:
        resp = httpx.post(BREVO_SEND_URL, json=payload, headers=headers, timeout=10.0)
        if 200 <= resp.status_code < 300:
            return True
        logger.warning(
            "Brevo email failed (%s) for %s: %s",
            resp.status_code,
            recipient,
            resp.text[:300],
        )
        return False
    except Exception as exc:
        logger.warning("Brevo email error for %s: %s", recipient, exc)
        return False


def send_transfer_received_email(
    recipient_email: str,
    recipient_name: Optional[str],
    sender_display: str,
    symbol: str,
    amount: float,
    note: Optional[str] = None,
) -> bool:
    """Notify a user by email that they just received an internal coin transfer."""
    sym = (symbol or "").upper()
    amt_str = _format_amount(amount)
    subject = f"You received {amt_str} {sym} on {config.EMAIL_FROM_NAME}"

    safe_recipient = html.escape(recipient_name or recipient_email)
    safe_sender = html.escape(sender_display or "Another user")
    safe_amt = html.escape(amt_str)
    safe_sym = html.escape(sym)
    safe_brand = html.escape(config.EMAIL_FROM_NAME)

    note_html = ""
    note_text = ""
    if note and note.strip():
        clean_note = note.strip()
        note_html = (
            f'<p style="margin:12px 0;padding:10px 12px;background:#f4f6f8;'
            f'border-radius:6px;color:#334155;"><strong>Note:</strong> '
            f'{html.escape(clean_note)}</p>'
        )
        note_text = f"\nNote: {clean_note}\n"

    html_body = (
        f'<div style="font-family:Arial,sans-serif;max-width:520px;margin:0 auto;'
        f'padding:24px;color:#0f172a;background:#ffffff;border:1px solid #e2e8f0;'
        f'border-radius:10px;">'
        f'<h2 style="margin:0 0 12px;color:#0f172a;">Coins Received</h2>'
        f'<p style="margin:0 0 12px;">Hi {safe_recipient},</p>'
        f'<p style="margin:0 0 16px;">You just received '
        f'<strong style="color:#16a34a;">+{safe_amt} {safe_sym}</strong> '
        f'from <strong>{safe_sender}</strong>.</p>'
        f'{note_html}'
        f'<p style="margin:16px 0 0;font-size:13px;color:#64748b;">'
        f'Log in to your {safe_brand} account to view your updated balance and transfer history.</p>'
        f'</div>'
    )

    text_body = (
        f"Hi {recipient_name or recipient_email},\n\n"
        f"You just received +{amt_str} {sym} from {sender_display or 'Another user'}.\n"
        f"{note_text}\n"
        f"Log in to your {config.EMAIL_FROM_NAME} account to view your updated balance and transfer history.\n"
    )

    return send_email(
        to_email=recipient_email,
        to_name=recipient_name,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
    )
