"""
Transactional email notifications via Brevo's HTTP API (free tier: 300/day).

Uses HTTPS via `httpx` so it works reliably on Render and other cloud hosts
without requiring outgoing SMTP ports. When `BREVO_API_KEY` or `EMAIL_FROM` is
unset, calls become safe no-ops so local dev and tests never fail.
"""
import html
import logging
import smtplib
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import format_datetime, make_msgid
from typing import Optional

import httpx

from . import config

logger = logging.getLogger(__name__)

BREVO_SEND_URL = "https://api.brevo.com/v3/smtp/email"
_last_email_error: str = ""


def get_last_email_error() -> str:
    return _last_email_error


def _is_misar_configured() -> bool:
    return bool(config.MISAR_API_KEY and config.EMAIL_FROM)


def _is_script_configured() -> bool:
    return bool(config.GMAIL_SCRIPT_URL)


def _is_smtp_configured() -> bool:
    return bool(config.SMTP_HOST and config.SMTP_USER and config.SMTP_PASSWORD)


def _is_brevo_configured() -> bool:
    return bool(config.BREVO_API_KEY and config.EMAIL_FROM)


def is_email_configured() -> bool:
    return (
        _is_misar_configured()
        or _is_script_configured()
        or _is_smtp_configured()
        or _is_brevo_configured()
    )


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
    msg["Reply-To"] = f"{config.EMAIL_FROM_NAME} <{from_addr}>"
    msg["Date"] = format_datetime(datetime.now(timezone.utc))
    domain = from_addr.split("@", 1)[1] if "@" in from_addr else "vantatrade.app"
    msg["Message-ID"] = make_msgid(domain=domain)
    msg["MIME-Version"] = "1.0"
    msg["X-Auto-Response-Suppress"] = "OOF, AutoReply"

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


def _send_via_misar(
    recipient: str,
    subject: str,
    html_body: str,
    text_body: Optional[str] = None,
) -> bool:
    """Send transactional email via MisarMail HTTP API (HTTPS, Render-safe)."""
    global _last_email_error
    payload = {
        "from": {
            "email": config.EMAIL_FROM,
            "name": config.EMAIL_FROM_NAME,
        },
        "to": [{"email": recipient}],
        "reply_to": {"email": config.EMAIL_FROM, "name": config.EMAIL_FROM_NAME},
        "subject": subject,
        "html": html_body,
    }
    if text_body:
        payload["text"] = text_body

    headers = {
        "Authorization": f"Bearer {config.MISAR_API_KEY}",
        "Content-Type": "application/json",
    }

    try:
        resp = httpx.post(config.MISAR_API_URL, json=payload, headers=headers, timeout=10.0)
        if 200 <= resp.status_code < 300:
            _last_email_error = ""
            return True
        _last_email_error = f"MisarMail {resp.status_code}: {resp.text[:220]}"
        logger.warning(
            "MisarMail email failed (%s) for %s: %s",
            resp.status_code,
            recipient,
            resp.text[:300],
        )
        return False
    except Exception as exc:
        _last_email_error = f"MisarMail request error: {exc}"
        logger.warning("MisarMail email error for %s: %s", recipient, exc)
        return False


def send_email(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: Optional[str] = None,
    to_name: Optional[str] = None,
) -> bool:
    """Send a single email via MisarMail HTTP API, Google Apps Script HTTPS,
    SMTP, or Brevo HTTP API. Returns True on success, False otherwise."""
    global _last_email_error
    recipient = (to_email or "").strip()
    if not recipient or not is_email_configured():
        _last_email_error = "Email service is not configured"
        return False

    if _is_misar_configured():
        return _send_via_misar(recipient, subject, html_body, text_body)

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
        "replyTo": {"name": config.EMAIL_FROM_NAME, "email": config.EMAIL_FROM},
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
    """Send a 6-digit signup verification code with copyable code, timestamp, and sleek dark fintech design."""
    safe_code = html.escape(code.strip())
    safe_brand = html.escape(config.EMAIL_FROM_NAME)
    now_utc = datetime.now(timezone.utc)
    sent_date = now_utc.strftime("%b %d, %Y")
    sent_time = now_utc.strftime("%H:%M:%S UTC")
    sent_stamp = f"{sent_date} • {sent_time}"

    subject = f"{config.EMAIL_FROM_NAME} verification code: {code}"

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{safe_brand} Verification Code</title>
</head>
<body style="margin:0;padding:0;background-color:#070b14;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#f8fafc;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#070b14;padding:32px 14px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:520px;background-color:#0f172a;border:1px solid #1e293b;border-radius:16px;overflow:hidden;">
          <!-- Gold Accent Bar -->
          <tr>
            <td style="height:4px;background:linear-gradient(90deg,#f59e0b,#fbbf24,#38bdf8);background-color:#f59e0b;font-size:0;line-height:0;">&nbsp;</td>
          </tr>
          <!-- Header -->
          <tr>
            <td style="padding:22px 26px;border-bottom:1px solid #1e293b;">
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
                <tr>
                  <td align="left" style="vertical-align:middle;">
                    <span style="color:#f8fafc;font-size:16px;font-weight:800;letter-spacing:1px;text-transform:uppercase;">
                      {safe_brand}
                    </span>
                  </td>
                  <td align="right" style="vertical-align:middle;">
                    <span style="display:inline-block;padding:5px 12px;border-radius:999px;background-color:#1e293b;border:1px solid #334155;color:#fbbf24;font-size:10px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;">
                      Security OTP
                    </span>
                  </td>
                </tr>
              </table>
            </td>
          </tr>
          <!-- Body -->
          <tr>
            <td style="padding:28px 26px 24px;">
              <h1 style="margin:0 0 8px;font-size:22px;line-height:1.3;font-weight:800;color:#f8fafc;">
                Verify your email address
              </h1>
              <p style="margin:0 0 22px;font-size:14px;line-height:1.6;color:#94a3b8;">
                Use the 6-digit verification code below to finish creating your {safe_brand} account.
              </p>

              <!-- Copyable OTP Box -->
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#020617;border:1px solid #334155;border-radius:12px;">
                <tr>
                  <td style="padding:24px 18px;text-align:center;">
                    <div style="font-size:11px;font-weight:700;letter-spacing:1px;text-transform:uppercase;color:#fbbf24;margin-bottom:10px;">
                      Verification Code
                    </div>
                    <div style="display:inline-block;padding:12px 26px;background-color:#0f172a;border:1.5px solid #f59e0b;border-radius:12px;font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;font-size:34px;font-weight:800;letter-spacing:8px;color:#ffffff;user-select:all;-webkit-user-select:all;-moz-user-select:all;cursor:pointer;">{safe_code}</div>
                    <div style="margin-top:12px;">
                      <span style="display:inline-block;padding:6px 14px;border-radius:999px;background-color:#1e293b;border:1px solid #334155;font-size:11px;font-weight:700;color:#fbbf24;letter-spacing:0.4px;">
                        &#128203; Tap code above to select &amp; copy
                      </span>
                    </div>
                  </td>
                </tr>
              </table>

              <!-- Metadata Table (Date, Time & Expiry) -->
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin-top:16px;background-color:#111c33;border:1px solid #1e293b;border-radius:10px;">
                <tr>
                  <td style="padding:11px 16px;border-bottom:1px solid #1e293b;font-size:12px;color:#94a3b8;">
                    Date &amp; Time Sent
                  </td>
                  <td align="right" style="padding:11px 16px;border-bottom:1px solid #1e293b;font-size:12px;font-weight:600;color:#e2e8f0;">
                    {html.escape(sent_stamp)}
                  </td>
                </tr>
                <tr>
                  <td style="padding:11px 16px;font-size:12px;color:#94a3b8;">
                    Valid For
                  </td>
                  <td align="right" style="padding:11px 16px;font-size:12px;font-weight:700;color:#34d399;">
                    {expires_minutes} minutes
                  </td>
                </tr>
              </table>
            </td>
          </tr>
          <!-- Footer -->
          <tr>
            <td style="padding:16px 26px 20px;background-color:#0b1120;border-top:1px solid #1e293b;">
              <p style="margin:0 0 6px;font-size:12px;line-height:1.5;color:#94a3b8;">
                If this email landed in your <strong style="color:#cbd5e1;">Spam / Junk</strong> folder, mark it as &ldquo;Not Spam&rdquo; so future alerts arrive in your Inbox.
              </p>
              <p style="margin:0;font-size:11px;color:#64748b;">
                If you did not request this code, you can safely ignore this message. &bull; {safe_brand}
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    text_body = (
        f"Hello,\n\n"
        f"Your {config.EMAIL_FROM_NAME} verification code is:\n\n"
        f"{code}\n\n"
        f"Sent at: {sent_stamp}\n"
        f"Valid for: {expires_minutes} minutes\n\n"
        f"If you did not request this, you can ignore this message.\n"
    )

    return send_email(
        to_email=to_email,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
    )


def send_custom_email(
    recipient_email: str,
    recipient_name: Optional[str],
    subject: str,
    message: str,
    category: str = "greeting",
) -> bool:
    """Send a clean, inbox-friendly custom message or season's greetings email
    from the Admin Panel with matching plain-text and HTML alternatives."""
    clean_subject = " ".join((subject or "").strip().split())[:160]
    clean_message = (message or "").strip()
    if not clean_subject or not clean_message:
        return False

    cat_map = {
        "greeting": ("Season's Greetings", "#fef3c7", "#92400e", "Warm wishes from our team"),
        "update": ("Platform Update", "#dbeafe", "#1e40af", "Latest news from your account"),
        "notice": ("Account Notice", "#e0e7ff", "#3730a3", "Important information for you"),
        "general": ("Message", "#f1f5f9", "#334155", "A note from the team"),
    }
    badge_text, badge_bg, badge_color, subtitle = cat_map.get(
        (category or "greeting").lower(), cat_map["general"]
    )

    greeting_name = (recipient_name or "").strip()
    hello_line = f"Hello {greeting_name}," if greeting_name else "Hello,"
    safe_hello = html.escape(hello_line)

    # Render paragraphs safely while preserving line breaks.
    paragraphs = [p.strip() for p in clean_message.splitlines() if p.strip()]
    para_html = "".join(
        f'<p style="margin:0 0 14px;font-size:15px;line-height:1.65;color:#1e293b;">{html.escape(p)}</p>'
        for p in paragraphs
    )
    body_html = f"""
      <p style="margin:0 0 14px;font-size:15px;line-height:1.6;color:#0f172a;font-weight:600;">{safe_hello}</p>
      {para_html}
      <p style="margin:18px 0 0;font-size:14px;line-height:1.6;color:#475569;">
        Warm regards,<br>
        <strong style="color:#0f172a;">{html.escape(config.EMAIL_FROM_NAME)}</strong>
      </p>
    """

    html_body = _wrap_email_template(
        badge_text=badge_text,
        badge_bg=badge_bg,
        badge_color=badge_color,
        accent_gradient="linear-gradient(135deg,#0f172a,#1e293b)",
        title=clean_subject,
        subtitle=subtitle,
        body_html=body_html,
        footer_note=f"You are receiving this message because you have an account on {config.EMAIL_FROM_NAME}. You can reply directly to this email if you have any questions.",
    )

    text_body = (
        f"{hello_line}\n\n"
        f"{clean_message}\n\n"
        f"Warm regards,\n"
        f"{config.EMAIL_FROM_NAME}\n\n"
        f"---\n"
        f"You are receiving this message because you have an account on {config.EMAIL_FROM_NAME}."
    )

    return send_email(
        to_email=recipient_email,
        subject=clean_subject,
        html_body=html_body,
        text_body=text_body,
        to_name=greeting_name or None,
    )
