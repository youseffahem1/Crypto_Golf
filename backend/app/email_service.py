"""
Transactional email notifications via Brevo's HTTP API (free tier: 300/day).

Uses HTTPS via `httpx` so it works reliably on Render and other cloud hosts
without requiring outgoing SMTP ports. When `BREVO_API_KEY` or `EMAIL_FROM` is
unset, calls become safe no-ops so local dev and tests never fail.
"""
import html
import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

import httpx

from . import config

logger = logging.getLogger(__name__)

BREVO_SEND_URL = "https://api.brevo.com/v3/smtp/email"
_last_email_error: str = ""


def get_last_email_error() -> str:
    return _last_email_error


def _is_script_configured() -> bool:
    return bool(config.GMAIL_SCRIPT_URL)


def _is_smtp_configured() -> bool:
    return bool(config.SMTP_HOST and config.SMTP_USER and config.SMTP_PASSWORD)


def _is_brevo_configured() -> bool:
    return bool(config.BREVO_API_KEY and config.EMAIL_FROM)


def is_email_configured() -> bool:
    return _is_script_configured() or _is_smtp_configured() or _is_brevo_configured()


def _format_amount(amount: float) -> str:
    formatted = f"{float(amount):.8f}".rstrip("0").rstrip(".")
    return formatted or "0"


def _wrap_email_template(
    badge_text: str,
    badge_bg: str,
    badge_color: str,
    accent_gradient: str,
    title: str,
    subtitle: str,
    body_html: str,
    footer_note: str,
) -> str:
    """Shared premium dark-fintech HTML shell compatible with Gmail/Outlook/Apple Mail."""
    safe_brand = html.escape(config.EMAIL_FROM_NAME)
    safe_badge = html.escape(badge_text)
    safe_title = html.escape(title)
    safe_subtitle = html.escape(subtitle)
    safe_footer = html.escape(footer_note)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{safe_title}</title>
</head>
<body style="margin:0;padding:0;background-color:#070b14;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#e2e8f0;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#070b14;padding:32px 14px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:540px;background-color:#0f172a;border:1px solid #1e293b;border-radius:16px;overflow:hidden;box-shadow:0 20px 50px rgba(0,0,0,0.45);">
          <!-- Top Gradient Accent -->
          <tr>
            <td style="height:4px;background:{accent_gradient};font-size:0;line-height:0;">&nbsp;</td>
          </tr>
          <!-- Brand Header -->
          <tr>
            <td style="padding:26px 28px 18px;border-bottom:1px solid #1e293b;">
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
                <tr>
                  <td align="left" style="vertical-align:middle;">
                    <span style="display:inline-block;padding:6px 12px;border-radius:8px;background-color:#131c31;border:1px solid #263449;color:#f8fafc;font-size:13px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;">
                      ◆ {safe_brand}
                    </span>
                  </td>
                  <td align="right" style="vertical-align:middle;">
                    <span style="display:inline-block;padding:5px 11px;border-radius:999px;background-color:{badge_bg};color:{badge_color};font-size:11px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;">
                      {safe_badge}
                    </span>
                  </td>
                </tr>
              </table>
            </td>
          </tr>
          <!-- Title & Body -->
          <tr>
            <td style="padding:28px;">
              <h1 style="margin:0 0 8px;font-size:22px;line-height:1.3;font-weight:700;color:#f8fafc;">
                {safe_title}
              </h1>
              <p style="margin:0 0 22px;font-size:14px;line-height:1.6;color:#94a3b8;">
                {safe_subtitle}
              </p>
              {body_html}
            </td>
          </tr>
          <!-- Footer -->
          <tr>
            <td style="padding:18px 28px 24px;background-color:#0b1220;border-top:1px solid #1e293b;">
              <p style="margin:0 0 6px;font-size:12px;line-height:1.5;color:#64748b;">
                {safe_footer}
              </p>
              <p style="margin:0;font-size:11px;color:#475569;">
                © {safe_brand} · Automated security &amp; account notification
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def _send_via_smtp(
    recipient: str,
    subject: str,
    html_body: str,
    text_body: Optional[str],
    to_name: Optional[str],
) -> bool:
    global _last_email_error
    from_addr = config.EMAIL_FROM or config.SMTP_USER
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"{config.EMAIL_FROM_NAME} <{from_addr}>"
    msg["To"] = f"{to_name.strip()} <{recipient}>" if to_name and to_name.strip() else recipient

    if text_body:
        msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        if config.SMTP_PORT == 465:
            with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=12) as server:
                server.login(config.SMTP_USER, config.SMTP_PASSWORD)
                server.sendmail(from_addr, [recipient], msg.as_string())
        else:
            with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=12) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(config.SMTP_USER, config.SMTP_PASSWORD)
                server.sendmail(from_addr, [recipient], msg.as_string())
        _last_email_error = ""
        return True
    except Exception as exc:
        _last_email_error = f"SMTP error: {exc}"
        logger.warning("SMTP email error for %s: %s", recipient, exc)
        return False


def _send_via_gmail_script(
    recipient: str,
    subject: str,
    html_body: str,
    text_body: Optional[str],
) -> bool:
    global _last_email_error
    payload = {
        "to": recipient,
        "subject": subject,
        "htmlBody": html_body,
        "textBody": text_body or "",
        "senderName": config.EMAIL_FROM_NAME,
    }
    if config.GMAIL_SCRIPT_SECRET:
        payload["secret"] = config.GMAIL_SCRIPT_SECRET
    try:
        resp = httpx.post(
            config.GMAIL_SCRIPT_URL,
            json=payload,
            follow_redirects=True,
            timeout=15.0,
        )
        if 200 <= resp.status_code < 300:
            # Google Apps Script returns JSON {"ok": true} on success; if an HTML
            # login/error page is returned, catch it clearly.
            ctype = (resp.headers.get("content-type") or "").lower()
            if "application/json" in ctype:
                data = resp.json()
                if data.get("ok"):
                    _last_email_error = ""
                    return True
                _last_email_error = f"Gmail Script error: {data.get('error', 'unknown error')}"
                return False
            if "accounts.google.com" in str(resp.url):
                _last_email_error = "Gmail Script is not public (deploy with Who has access: Anyone)"
                return False
            _last_email_error = ""
            return True
        _last_email_error = f"Gmail Script {resp.status_code}: {resp.text[:200]}"
        return False
    except Exception as exc:
        _last_email_error = f"Gmail Script error: {exc}"
        logger.warning("Gmail Script error for %s: %s", recipient, exc)
        return False


def send_email(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: Optional[str] = None,
    to_name: Optional[str] = None,
) -> bool:
    """Send a single email via Google Apps Script HTTPS (preferred on Render),
    SMTP, or Brevo HTTP API. Returns True on success, False otherwise."""
    global _last_email_error
    recipient = (to_email or "").strip()
    if not recipient or not is_email_configured():
        _last_email_error = "Email service is not configured"
        return False

    if _is_script_configured():
        return _send_via_gmail_script(recipient, subject, html_body, text_body)

    if _is_smtp_configured():
        return _send_via_smtp(recipient, subject, html_body, text_body, to_name)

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
            _last_email_error = ""
            return True
        _last_email_error = f"Brevo {resp.status_code}: {resp.text[:220]}"
        logger.warning(
            "Brevo email failed (%s) for %s: %s",
            resp.status_code,
            recipient,
            resp.text[:300],
        )
        return False
    except Exception as exc:
        _last_email_error = f"Brevo request error: {exc}"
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
    subject = f"+{amt_str} {sym} received on {config.EMAIL_FROM_NAME}"

    safe_recipient = html.escape(recipient_name or recipient_email)
    safe_sender = html.escape(sender_display or "Another user")
    safe_amt = html.escape(amt_str)
    safe_sym = html.escape(sym)

    note_block = ""
    note_text = ""
    if note and note.strip():
        clean_note = note.strip()
        note_block = f"""
        <div style="margin-top:16px;padding:14px 16px;background-color:#131c31;border-left:3px solid #38bdf8;border-radius:8px;">
          <div style="font-size:11px;font-weight:700;letter-spacing:0.7px;text-transform:uppercase;color:#38bdf8;margin-bottom:4px;">
            Sender Note
          </div>
          <div style="font-size:14px;line-height:1.5;color:#e2e8f0;">
            {html.escape(clean_note)}
          </div>
        </div>"""
        note_text = f"\nNote: {clean_note}\n"

    body_html = f"""
      <!-- Amount Highlight Card -->
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:linear-gradient(135deg,#0d2329 0%,#131c31 100%);border:1px solid #1e3a44;border-radius:12px;">
        <tr>
          <td style="padding:22px;text-align:center;">
            <div style="font-size:11px;font-weight:700;letter-spacing:1px;text-transform:uppercase;color:#6ee7b7;margin-bottom:8px;">
              Amount Credited
            </div>
            <div style="font-size:32px;line-height:1.15;font-weight:800;color:#34d399;letter-spacing:-0.5px;">
              +{safe_amt} <span style="font-size:20px;color:#a7f3d0;">{safe_sym}</span>
            </div>
          </td>
        </tr>
      </table>

      <!-- Transaction Details Table -->
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin-top:16px;background-color:#131c31;border:1px solid #1e293b;border-radius:12px;">
        <tr>
          <td style="padding:14px 16px;border-bottom:1px solid #1e293b;font-size:13px;color:#94a3b8;">From</td>
          <td align="right" style="padding:14px 16px;border-bottom:1px solid #1e293b;font-size:13px;font-weight:600;color:#f8fafc;">{safe_sender}</td>
        </tr>
        <tr>
          <td style="padding:14px 16px;border-bottom:1px solid #1e293b;font-size:13px;color:#94a3b8;">Asset</td>
          <td align="right" style="padding:14px 16px;border-bottom:1px solid #1e293b;font-size:13px;font-weight:600;color:#f8fafc;">{safe_sym}</td>
        </tr>
        <tr>
          <td style="padding:14px 16px;font-size:13px;color:#94a3b8;">Status</td>
          <td align="right" style="padding:14px 16px;font-size:13px;font-weight:700;color:#34d399;">● Completed</td>
        </tr>
      </table>
      {note_block}
    """

    html_body = _wrap_email_template(
        badge_text="Coins Received",
        badge_bg="rgba(16,185,129,0.16)",
        badge_color="#34d399",
        accent_gradient="linear-gradient(90deg,#10b981 0%,#38bdf8 100%)",
        title="You received a transfer!",
        subtitle=f"Hi {safe_recipient}, your {config.EMAIL_FROM_NAME} balance has been credited instantly.",
        body_html=body_html,
        footer_note=f"Log in to your {config.EMAIL_FROM_NAME} account to view your updated balance and full transfer history.",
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


def send_verification_code_email(to_email: str, code: str, expires_minutes: int = 10) -> bool:
    """Send a 6-digit signup verification code to prevent spam registrations."""
    safe_code = html.escape(code)
    subject = f"{code} is your {config.EMAIL_FROM_NAME} verification code"

    body_html = f"""
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#131c31;border:1px solid #1d4ed8;border-radius:12px;">
        <tr>
          <td style="padding:26px 20px;text-align:center;">
            <div style="font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:#38bdf8;margin-bottom:10px;">
              Your Verification Code
            </div>
            <div style="display:inline-block;padding:14px 26px;background-color:#0b1220;border:1px solid #2563eb;border-radius:10px;font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;font-size:34px;font-weight:800;letter-spacing:8px;color:#f8fafc;">
              {safe_code}
            </div>
            <div style="margin-top:12px;font-size:12px;color:#94a3b8;">
              This code expires in <strong style="color:#e2e8f0;">{expires_minutes} minutes</strong>.
            </div>
          </td>
        </tr>
      </table>

      <p style="margin:18px 0 0;font-size:13px;line-height:1.6;color:#94a3b8;">
        Enter this 6-digit code on the sign-up screen to verify your email address and activate your account.
      </p>
    """

    html_body = _wrap_email_template(
        badge_text="Email Verification",
        badge_bg="rgba(56,189,248,0.16)",
        badge_color="#38bdf8",
        accent_gradient="linear-gradient(90deg,#38bdf8 0%,#6366f1 100%)",
        title="Verify your email address",
        subtitle=f"Use the code below to complete your {config.EMAIL_FROM_NAME} registration.",
        body_html=body_html,
        footer_note="If you did not try to create an account, you can safely ignore this email — no account was created.",
    )

    text_body = (
        f"Your {config.EMAIL_FROM_NAME} verification code is: {code}\n\n"
        f"This code expires in {expires_minutes} minutes.\n"
        f"If you did not request this code, you can safely ignore this email.\n"
    )

    return send_email(
        to_email=to_email,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
    )
