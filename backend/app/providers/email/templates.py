"""Safe HTML and plain-text email templates for business owner notifications (Phase 8.4)."""

from datetime import datetime, timezone
import html
from typing import Optional, Tuple
import uuid


_SCORE_BADGE_STYLES = {
    "hot": ("HOT LEAD", "#b91c1c", "#fee2e2"),
    "warm": ("WARM LEAD", "#b45309", "#fef3c7"),
    "cold": ("COLD LEAD", "#1d4ed8", "#dbeafe"),
}


def _clean_text_field(value: Optional[str], fallback: str = "Not provided") -> str:
    if value is None:
        return fallback
    cleaned = str(value).strip()
    return cleaned if cleaned else fallback


def _format_created_at(created_at: Optional[datetime]) -> str:
    if created_at is None:
        return "Unknown"
    dt = created_at
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def render_new_lead_notification_email(
    *,
    business_name: str,
    lead_id: uuid.UUID,
    score: str,
    source_channel: str,
    created_at: Optional[datetime],
    customer_name: Optional[str] = None,
    customer_contact: Optional[str] = None,
    customer_need: Optional[str] = None,
) -> Tuple[str, str, str]:
    """Renders `(subject, html_body, text_body)` for a new captured lead notification.

    Security guarantee:
    - All business and customer-supplied fields are HTML-escaped (`html.escape(..., quote=True)`)
      before interpolation into the HTML body.
    - Contains zero internal prompts, tokens, or secrets.
    """
    normalized_score = str(score or "warm").strip().lower()
    badge_label, badge_color, badge_bg = _SCORE_BADGE_STYLES.get(
        normalized_score,
        ("LEAD", "#334155", "#f1f5f9"),
    )

    safe_business_plain = _clean_text_field(business_name, "Your Business").replace("\r", " ").replace("\n", " ")
    safe_name_plain = _clean_text_field(customer_name)
    safe_contact_plain = _clean_text_field(customer_contact)
    safe_need_plain = _clean_text_field(customer_need, "No specific details recorded")
    safe_channel_plain = _clean_text_field(source_channel, "web").lower()
    created_str = _format_created_at(created_at)

    subject = f"[{badge_label}] New lead captured for {safe_business_plain}"

    text_body = "\n".join(
        [
            f"New Lead Notification - {safe_business_plain}",
            "=" * 48,
            f"Lead Classification : {normalized_score.upper()}",
            f"Customer Name       : {safe_name_plain}",
            f"Contact Info        : {safe_contact_plain}",
            f"Stated Need         : {safe_need_plain}",
            f"Source Channel      : {safe_channel_plain}",
            f"Captured At         : {created_str}",
            f"Lead Reference ID   : {lead_id}",
            "",
            "This automated alert was sent by AgentDesk when the lead was captured.",
        ]
    )

    esc_business = html.escape(safe_business_plain, quote=True)
    esc_name = html.escape(safe_name_plain, quote=True)
    esc_contact = html.escape(safe_contact_plain, quote=True)
    esc_need = html.escape(safe_need_plain, quote=True).replace("\n", "<br>")
    esc_channel = html.escape(safe_channel_plain, quote=True)
    esc_score = html.escape(normalized_score.upper(), quote=True)
    esc_created = html.escape(created_str, quote=True)
    esc_lead_id = html.escape(str(lead_id), quote=True)

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>New Lead Captured</title>
</head>
<body style="margin:0;padding:24px;background-color:#f8fafc;font-family:Arial,Helvetica,sans-serif;color:#0f172a;">
  <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;">
    <tr>
      <td style="padding:20px 24px;background-color:#0f172a;color:#ffffff;">
        <div style="font-size:13px;letter-spacing:0.04em;text-transform:uppercase;color:#cbd5e1;">AgentDesk Lead Alert</div>
        <h1 style="margin:6px 0 0 0;font-size:20px;line-height:1.3;">New Lead for {esc_business}</h1>
      </td>
    </tr>
    <tr>
      <td style="padding:24px;">
        <div style="margin-bottom:16px;">
          <span style="display:inline-block;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:bold;color:{badge_color};background-color:{badge_bg};">
            {html.escape(badge_label, quote=True)} ({esc_score})
          </span>
        </div>
        <table role="presentation" cellpadding="8" cellspacing="0" width="100%" style="border-collapse:collapse;font-size:14px;">
          <tr style="border-bottom:1px solid #e2e8f0;">
            <td width="34%" style="font-weight:bold;color:#475569;">Customer Name</td>
            <td style="color:#0f172a;">{esc_name}</td>
          </tr>
          <tr style="border-bottom:1px solid #e2e8f0;">
            <td style="font-weight:bold;color:#475569;">Contact Info</td>
            <td style="color:#0f172a;">{esc_contact}</td>
          </tr>
          <tr style="border-bottom:1px solid #e2e8f0;">
            <td style="font-weight:bold;color:#475569;vertical-align:top;">Stated Need</td>
            <td style="color:#0f172a;">{esc_need}</td>
          </tr>
          <tr style="border-bottom:1px solid #e2e8f0;">
            <td style="font-weight:bold;color:#475569;">Source Channel</td>
            <td style="color:#0f172a;">{esc_channel}</td>
          </tr>
          <tr style="border-bottom:1px solid #e2e8f0;">
            <td style="font-weight:bold;color:#475569;">Captured At</td>
            <td style="color:#0f172a;">{esc_created}</td>
          </tr>
          <tr>
            <td style="font-weight:bold;color:#475569;">Lead ID</td>
            <td style="color:#64748b;font-family:monospace;font-size:12px;">{esc_lead_id}</td>
          </tr>
        </table>
      </td>
    </tr>
    <tr>
      <td style="padding:14px 24px;background-color:#f8fafc;border-top:1px solid #e2e8f0;font-size:12px;color:#64748b;">
        Automated notification dispatched by AgentDesk. Follow up promptly in your dashboard Lead Inbox.
      </td>
    </tr>
  </table>
</body>
</html>"""

    return subject, html_body, text_body


def render_notification_email_verification_email(
    *,
    business_name: str,
    verification_email: str,
    verification_url: str,
    verification_code: str,
    expires_minutes: int = 30,
) -> Tuple[str, str, str]:
    """Renders `(subject, html_body, text_body)` for verifying an alternative notification email."""
    safe_business = (
        _clean_text_field(business_name, "Your Business")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    safe_email = _clean_text_field(verification_email)
    subject = f"Verify your AgentDesk notification email for {safe_business}"

    text_body = "\n".join(
        [
            f"AgentDesk Notification Email Verification - {safe_business}",
            "=" * 56,
            f"Requested Notification Email : {safe_email}",
            f"Verification Expires In      : {expires_minutes} minutes",
            "",
            "To enable automated lead & alert notifications to this email address, verify using either:",
            f"1) Verification link: {verification_url}",
            f"2) Verification code: {verification_code}",
            "",
            "If you did not request this change in AgentDesk Workspace Settings, you can safely ignore this message.",
        ]
    )

    esc_business = html.escape(safe_business, quote=True)
    esc_email = html.escape(safe_email, quote=True)
    esc_url = html.escape(verification_url, quote=True)
    esc_code = html.escape(verification_code, quote=True)

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Verify Notification Email</title>
</head>
<body style="margin:0;padding:24px;background-color:#f8fafc;font-family:Arial,Helvetica,sans-serif;color:#0f172a;">
  <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;">
    <tr>
      <td style="padding:20px 24px;background-color:#0f172a;color:#ffffff;">
        <div style="font-size:13px;letter-spacing:0.04em;text-transform:uppercase;color:#cbd5e1;">AgentDesk Security &amp; Alerts</div>
        <h1 style="margin:6px 0 0 0;font-size:20px;line-height:1.3;">Verify Notification Email</h1>
      </td>
    </tr>
    <tr>
      <td style="padding:24px;font-size:14px;line-height:1.6;">
        <p style="margin-top:0;">You requested to receive automated notifications for <strong>{esc_business}</strong> at <strong>{esc_email}</strong>.</p>
        <p>Click the button below or paste the verification code into Workspace Settings within {int(expires_minutes)} minutes:</p>
        <p style="margin:20px 0;">
          <a href="{esc_url}" style="display:inline-block;padding:10px 18px;background-color:#b91c1c;color:#ffffff;text-decoration:none;border-radius:6px;font-weight:bold;">
            Verify Notification Email
          </a>
        </p>
        <div style="padding:12px 14px;background-color:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;font-family:monospace;font-size:13px;word-break:break-all;">
          {esc_code}
        </div>
        <p style="margin-bottom:0;margin-top:18px;font-size:12px;color:#64748b;">
          Your login email and Google Calendar account remain separate. If you did not make this request, ignore this email.
        </p>
      </td>
    </tr>
  </table>
</body>
</html>"""

    return subject, html_body, text_body


_EVENT_BADGE_STYLES = {
    "success": ("ALERT", "#15803d", "#dcfce7"),
    "warning": ("WARNING", "#b45309", "#fef3c7"),
    "error": ("ACTION NEEDED", "#b91c1c", "#fee2e2"),
    "info": ("UPDATE", "#1d4ed8", "#dbeafe"),
}


def render_event_notification_email(
    *,
    business_name: str,
    event_type: str,
    severity: str,
    title: str,
    message: str,
    action_url: Optional[str] = None,
    created_at: Optional[datetime] = None,
) -> Tuple[str, str, str]:
    """Renders HTML-escaped `(subject, html_body, text_body)` for generic owner event notifications."""
    safe_business = (
        _clean_text_field(business_name, "Your Business")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    safe_title = _clean_text_field(title, "Business Alert").replace("\r", " ").replace("\n", " ")
    safe_message = _clean_text_field(message, "A new business event occurred.")
    safe_event = _clean_text_field(event_type, "update").replace("_", " ").upper()
    norm_severity = str(severity or "info").strip().lower()
    badge_label, badge_color, badge_bg = _EVENT_BADGE_STYLES.get(
        norm_severity,
        ("UPDATE", "#334155", "#f1f5f9"),
    )
    created_str = _format_created_at(created_at)

    safe_action_url: Optional[str] = None
    if isinstance(action_url, str) and (
        action_url.strip().startswith("https://")
        or action_url.strip().startswith("http://")
    ):
        safe_action_url = action_url.strip()

    subject = f"[{badge_label}] {safe_title} - {safe_business}"

    text_lines = [
        f"{safe_title} - {safe_business}",
        "=" * 56,
        f"Category : {safe_event}",
        f"Time     : {created_str}",
        "",
        safe_message,
    ]
    if safe_action_url:
        text_lines.extend(["", f"Open Dashboard: {safe_action_url}"])
    text_lines.extend(
        [
            "",
            "Manage your notification channels and event preferences in AgentDesk Workspace Settings.",
        ]
    )
    text_body = "\n".join(text_lines)

    esc_business = html.escape(safe_business, quote=True)
    esc_title = html.escape(safe_title, quote=True)
    esc_message = html.escape(safe_message, quote=True).replace("\n", "<br>")
    esc_event = html.escape(safe_event, quote=True)
    esc_created = html.escape(created_str, quote=True)
    esc_badge = html.escape(badge_label, quote=True)

    action_block = ""
    if safe_action_url:
        esc_url = html.escape(safe_action_url, quote=True)
        action_block = (
            f'<p style="margin:20px 0 0 0;">'
            f'<a href="{esc_url}" style="display:inline-block;padding:10px 18px;background-color:#b91c1c;'
            f'color:#ffffff;text-decoration:none;border-radius:6px;font-weight:bold;font-size:13px;">'
            f"View in AgentDesk</a></p>"
        )

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>{esc_title}</title>
</head>
<body style="margin:0;padding:24px;background-color:#f8fafc;font-family:Arial,Helvetica,sans-serif;color:#0f172a;">
  <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;">
    <tr>
      <td style="padding:20px 24px;background-color:#0f172a;color:#ffffff;">
        <div style="font-size:12px;letter-spacing:0.04em;text-transform:uppercase;color:#cbd5e1;">AgentDesk Notification &bull; {esc_event}</div>
        <h1 style="margin:6px 0 0 0;font-size:19px;line-height:1.3;">{esc_title}</h1>
      </td>
    </tr>
    <tr>
      <td style="padding:24px;font-size:14px;line-height:1.6;">
        <div style="margin-bottom:14px;">
          <span style="display:inline-block;padding:4px 10px;border-radius:999px;font-size:11px;font-weight:bold;color:{badge_color};background-color:{badge_bg};">
            {esc_badge} &bull; {esc_business}
          </span>
        </div>
        <p style="margin:0 0 12px 0;color:#0f172a;">{esc_message}</p>
        <p style="margin:0;font-size:12px;color:#64748b;">Recorded at {esc_created}</p>
        {action_block}
      </td>
    </tr>
    <tr>
      <td style="padding:14px 24px;background-color:#f8fafc;border-top:1px solid #e2e8f0;font-size:12px;color:#64748b;">
        Manage notification channels and event preferences in AgentDesk Settings.
      </td>
    </tr>
    </table>
</body>
</html>"""

    return subject, html_body, text_body


def render_signup_verification_email(
    *,
    recipient_name: Optional[str],
    verification_code: str,
    expires_minutes: int = 10,
) -> Tuple[str, str, str]:
    """Renders `(subject, html_body, text_body)` for account email verification during signup."""
    safe_name = _clean_text_field(recipient_name, "there").replace("\r", " ").replace("\n", " ")
    safe_code = str(verification_code).strip()
    ttl = max(1, int(expires_minutes))

    subject = "Verify your AgentDesk email address"

    text_body = "\n".join(
        [
            f"Hi {safe_name},",
            "",
            "Welcome to AgentDesk! Use the 6-digit verification code below to verify your email address:",
            "",
            f"    {safe_code}",
            "",
            f"This code expires in {ttl} minutes and can only be used once.",
            "If you did not create an AgentDesk account, you can safely ignore this email.",
        ]
    )

    esc_name = html.escape(safe_name, quote=True)
    esc_code = html.escape(safe_code, quote=True)

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Verify Your Email</title>
</head>
<body style="margin:0;padding:24px;background-color:#f8fafc;font-family:Arial,Helvetica,sans-serif;color:#0f172a;">
  <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;">
    <tr>
      <td style="padding:20px 24px;background-color:#0f172a;color:#ffffff;">
        <div style="font-size:12px;letter-spacing:0.04em;text-transform:uppercase;color:#cbd5e1;">AgentDesk Account Security</div>
        <h1 style="margin:6px 0 0 0;font-size:19px;line-height:1.3;">Verify your email address</h1>
      </td>
    </tr>
    <tr>
      <td style="padding:24px;font-size:14px;line-height:1.6;">
        <p style="margin:0 0 12px 0;">Hi {esc_name},</p>
        <p style="margin:0 0 16px 0;">Enter the 6-digit code below in AgentDesk to complete your sign-up:</p>
        <div style="margin:18px 0;padding:16px 20px;background-color:#f1f5f9;border:1px solid #cbd5e1;border-radius:8px;text-align:center;">
          <span style="font-size:28px;font-weight:bold;letter-spacing:0.28em;color:#0f172a;font-family:'Courier New',Courier,monospace;">{esc_code}</span>
        </div>
        <p style="margin:0 0 10px 0;font-size:13px;color:#475569;">This code expires in {ttl} minutes. Never share this code with anyone.</p>
        <p style="margin:0;font-size:12px;color:#64748b;">If you did not create an AgentDesk account, you can safely ignore this message.</p>
      </td>
    </tr>
  </table>
</body>
</html>"""

    return subject, html_body, text_body


def render_password_reset_email(
    *,
    recipient_name: Optional[str],
    reset_url: str,
    expires_minutes: int = 15,
) -> Tuple[str, str, str]:
    """Renders `(subject, html_body, text_body)` for single-use password reset."""
    safe_name = _clean_text_field(recipient_name, "there").replace("\r", " ").replace("\n", " ")
    safe_url = str(reset_url).strip()
    ttl = max(1, int(expires_minutes))

    subject = "Reset your AgentDesk password"

    text_body = "\n".join(
        [
            f"Hi {safe_name},",
            "",
            "We received a request to reset the password for your AgentDesk account.",
            f"Use the one-time link below within {ttl} minutes to choose a new password:",
            "",
            safe_url,
            "",
            "If you did not request a password reset, you can safely ignore this email—your current password has not changed.",
        ]
    )

    esc_name = html.escape(safe_name, quote=True)
    esc_url = html.escape(safe_url, quote=True)

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Reset Your Password</title>
</head>
<body style="margin:0;padding:24px;background-color:#f8fafc;font-family:Arial,Helvetica,sans-serif;color:#0f172a;">
  <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;">
    <tr>
      <td style="padding:20px 24px;background-color:#0f172a;color:#ffffff;">
        <div style="font-size:12px;letter-spacing:0.04em;text-transform:uppercase;color:#cbd5e1;">AgentDesk Account Security</div>
        <h1 style="margin:6px 0 0 0;font-size:19px;line-height:1.3;">Reset your password</h1>
      </td>
    </tr>
    <tr>
      <td style="padding:24px;font-size:14px;line-height:1.6;">
        <p style="margin:0 0 12px 0;">Hi {esc_name},</p>
        <p style="margin:0 0 16px 0;">We received a request to reset the password for your AgentDesk account. Click the button below to set a new password:</p>
        <p style="margin:20px 0;">
          <a href="{esc_url}" style="display:inline-block;padding:12px 20px;background-color:#9e1b32;color:#ffffff;text-decoration:none;border-radius:6px;font-weight:bold;font-size:14px;">Reset Password</a>
        </p>
        <p style="margin:0 0 10px 0;font-size:12px;color:#475569;word-break:break-all;">Or copy and paste this link into your browser:<br />{esc_url}</p>
        <p style="margin:0 0 8px 0;font-size:13px;color:#475569;">This link expires in {ttl} minutes and can only be used once.</p>
        <p style="margin:0;font-size:12px;color:#64748b;">If you did not request a password reset, you can safely ignore this email.</p>
      </td>
    </tr>
  </table>
</body>
</html>"""

    return subject, html_body, text_body
