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
    """Clean, high-deliverability HTML shell (light card + dark brand header)
    designed to avoid spam filters while keeping a premium fintech look."""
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
<body style="margin:0;padding:0;background-color:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#f1f5f9;padding:28px 14px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:520px;background-color:#ffffff;border:1px solid #e2e8f0;border-radius:14px;overflow:hidden;">
          <!-- Dark Brand Header -->
          <tr>
            <td style="padding:20px 26px;background-color:#0f172a;border-bottom:3px solid #f59e0b;">
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
                <tr>
                  <td align="left" style="vertical-align:middle;">
                    <span style="color:#f8fafc;font-size:15px;font-weight:700;letter-spacing:0.8px;">
                      {safe_brand}
                    </span>
                  </td>
                  <td align="right" style="vertical-align:middle;">
                    <span style="display:inline-block;padding:4px 10px;border-radius:999px;background-color:{badge_bg};color:{badge_color};font-size:11px;font-weight:700;letter-spacing:0.5px;text-transform:uppercase;">
                      {safe_badge}
                    </span>
                  </td>
                </tr>
              </table>
            </td>
          </tr>
          <!-- Title & Body -->
          <tr>
            <td style="padding:26px;">
              <h1 style="margin:0 0 8px;font-size:21px;line-height:1.3;font-weight:700;color:#0f172a;">
                {safe_title}
              </h1>
              <p style="margin:0 0 20px;font-size:14px;line-height:1.6;color:#475569;">
                {safe_subtitle}
              </p>
              {body_html}
            </td>
          </tr>
          <!-- Footer -->
          <tr>
            <td style="padding:16px 26px 20px;background-color:#f8fafc;border-top:1px solid #e2e8f0;">
              <p style="margin:0 0 6px;font-size:12px;line-height:1.5;color:#64748b;">
                {safe_footer}
              </p>
              <p style="margin:0;font-size:11px;color:#94a3b8;">
                {safe_brand}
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
    html_body: Optional[str],
    text_body: Optional[str],
) -> bool:
    global _last_email_error
    payload = {
        "to": recipient,
        "subject": subject,
        "textBody": text_body or "",
        "senderName": config.EMAIL_FROM_NAME,
    }
    if html_body:
        payload["htmlBody"] = html_body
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
        # Send clean plain-text via Gmail Apps Script so personal @gmail.com
        # senders avoid automated-HTML spam filtering and land in Inbox.
        return _send_via_gmail_script(recipient, subject, None, text_body)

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
        <div style="margin-top:14px;padding:12px 14px;background-color:#f8fafc;border-left:3px solid #0284c7;border-radius:6px;">
          <div style="font-size:11px;font-weight:700;letter-spacing:0.6px;text-transform:uppercase;color:#0284c7;margin-bottom:4px;">
            Sender Note
          </div>
          <div style="font-size:14px;line-height:1.5;color:#1e293b;">
            {html.escape(clean_note)}
          </div>
        </div>"""
        note_text = f"\nNote: {clean_note}\n"

    body_html = f"""
      <!-- Amount Highlight Card -->
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#ecfdf5;border:1px solid #a7f3d0;border-radius:10px;">
        <tr>
          <td style="padding:20px;text-align:center;">
            <div style="font-size:11px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:#047857;margin-bottom:6px;">
              Amount Credited
            </div>
            <div style="font-size:30px;line-height:1.15;font-weight:800;color:#065f46;letter-spacing:-0.5px;">
              +{safe_amt} <span style="font-size:18px;color:#047857;">{safe_sym}</span>
            </div>
          </td>
        </tr>
      </table>

      <!-- Transaction Details Table -->
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin-top:14px;background-color:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;">
        <tr>
          <td style="padding:12px 16px;border-bottom:1px solid #e2e8f0;font-size:13px;color:#64748b;">From</td>
          <td align="right" style="padding:12px 16px;border-bottom:1px solid #e2e8f0;font-size:13px;font-weight:600;color:#0f172a;">{safe_sender}</td>
        </tr>
        <tr>
          <td style="padding:12px 16px;border-bottom:1px solid #e2e8f0;font-size:13px;color:#64748b;">Asset</td>
          <td align="right" style="padding:12px 16px;border-bottom:1px solid #e2e8f0;font-size:13px;font-weight:600;color:#0f172a;">{safe_sym}</td>
        </tr>
        <tr>
          <td style="padding:12px 16px;font-size:13px;color:#64748b;">Status</td>
          <td align="right" style="padding:12px 16px;font-size:13px;font-weight:700;color:#059669;">Completed</td>
        </tr>
      </table>
      {note_block}
    """

    html_body = _wrap_email_template(
        badge_text="Coins Received",
        badge_bg="#065f46",
        badge_color="#a7f3d0",
        accent_gradient="#10b981",
        title="You received a transfer",
        subtitle=f"Hi {safe_recipient}, your {config.EMAIL_FROM_NAME} balance has been credited.",
        body_html=body_html,
        footer_note=f"Open your {config.EMAIL_FROM_NAME} account to view your updated balance and transfer history.",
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
    subject = f"{config.EMAIL_FROM_NAME} verification code: {code}"

    body_html = f"""
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;">
        <tr>
          <td style="padding:22px 18px;text-align:center;">
            <div style="font-size:11px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:#475569;margin-bottom:8px;">
              Verification Code
            </div>
            <div style="font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;font-size:32px;font-weight:800;letter-spacing:6px;color:#0f172a;">
              {safe_code}
            </div>
            <div style="margin-top:8px;font-size:12px;color:#64748b;">
              Valid for {expires_minutes} minutes
            </div>
          </td>
        </tr>
      </table>

      <p style="margin:16px 0 0;font-size:13px;line-height:1.6;color:#475569;">
        Enter this 6-digit code on the sign-up screen to verify your email address.
      </p>
    """

    html_body = _wrap_email_template(
        badge_text="Verification",
        badge_bg="#1e293b",
        badge_color="#f8fafc",
        accent_gradient="#f59e0b",
        title="Verify your email address",
        subtitle=f"Use the code below to finish creating your {config.EMAIL_FROM_NAME} account.",
        body_html=body_html,
        footer_note="If you did not request this code, you can ignore this email.",
    )

    text_body = (
        f"Hello,\n\n"
        f"Your {config.EMAIL_FROM_NAME} verification code is: {code}\n\n"
        f"This code is valid for {expires_minutes} minutes.\n"
        f"If you did not request this, you can ignore this message.\n"
    )

    return send_email(
        to_email=to_email,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
    )
