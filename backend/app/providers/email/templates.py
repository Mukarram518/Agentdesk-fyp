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
