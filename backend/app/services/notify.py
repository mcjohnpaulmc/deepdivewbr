"""Email notifications (spec §4.14): Friday reminder, new-hypothesis alerts, sync failures, budget alerts, welcome.

Every email is HTML-escaped, logged in Notification_Log, and de-duplicated per
job run and recipient through Redis, so a retried job never sends twice.
"""

from __future__ import annotations

import html
import smtplib
import ssl
from datetime import timedelta
from email.mime.text import MIMEText
from typing import Any

from app.core.fiscal import fy_start_year, fy_week, fy_week_label, fy_week_range
from app.services.common import Ctx, get_setting, new_id
from app.store.tables import now_iso

e = html.escape


def _send(ctx: Ctx, kind: str, to: list[str], subject: str, body_html: str, dedupe: str, ref: str = "") -> bool:
    to = sorted({t for t in to if t and "\n" not in t and "\r" not in t})
    subject = " ".join(subject.split())  # no CR/LF or other control whitespace can reach the header
    if not to:
        return False
    if not ctx.kv.set_if_absent(f"mail:{dedupe}", "1", 14 * 24 * 3600):
        return False
    wrapper = (f"<div style='font-family:Arial,sans-serif;font-size:14px;color:#13203B;max-width:640px'>{body_html}"
               f"<p style='color:#8792A8;font-size:12px;margin-top:24px'>Campaign Intelligence · <a href='{e(ctx.settings.base_url)}/app/'>Open the app</a>"
               "</p></div>")
    status = "Sent"
    try:
        if ctx.settings.mail_sender:
            ctx.ws.send_mail(ctx.settings.mail_sender, to, subject[:200], wrapper)
        elif ctx.settings.smtp_host:
            _smtp(ctx, to, subject[:200], wrapper)
        elif not ctx.settings.is_production and type(ctx.ws).__name__ == "FakeWorkspace":
            ctx.ws.send_mail("noreply@localhost", to, subject[:200], wrapper)  # local development: captured, not sent
        else:
            status = "Not configured"
    except Exception:
        status = "Failed"
        ctx.kv.delete(f"mail:{dedupe}")  # allow a retry
    ctx.t("Notification_Log").insert({"notif_id": new_id(ctx, "NTF"), "at": now_iso(), "kind": kind, "recipients": to, "subject": subject[:200],
                                      "status": status, "ref": ref})
    return status == "Sent"


def _smtp(ctx: Ctx, to: list[str], subject: str, body: str) -> None:  # pragma: no cover - network
    s = ctx.settings
    msg = MIMEText(body, "html", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, s.smtp_from, ", ".join(to)
    with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        if s.smtp_user:
            smtp.login(s.smtp_user, s.smtp_password.get_secret_value())
        smtp.sendmail(s.smtp_from, to, msg.as_string())


def _fmt(template: str, **kw: str) -> str:
    out = template
    for k, v in kw.items():
        out = out.replace("{" + k + "}", v)
    return out


def welcome(ctx: Ctx, user_id: str) -> None:
    u = ctx.t("Users").get(user_id)
    if u is None:
        return
    body = (f"<p>Hi {e(u['name'])},</p><p>You've been added to <b>Campaign Intelligence</b> as <b>{e(u['role'])}</b>. "
            f"Sign in with your Google Workspace account:</p><p><a href='{e(ctx.settings.base_url)}/app/'>{e(ctx.settings.base_url)}/app/</a></p>")
    _send(ctx, "welcome", [u["email"]], "You've been added to Campaign Intelligence", body, f"welcome:{user_id}", user_id)


def friday_reminder(ctx: Ctx, force: bool = False) -> int:
    delivery = get_setting(ctx, "notification_delivery")
    if not delivery.get("friday_reminder") and not force:
        return 0
    from app.services.sheets import sheet_status_for_user
    from app.services.users import _user_to_current

    content = get_setting(ctx, "notification_content")
    today = ctx.today()
    week_label = fy_week_label(today)
    first, last = fy_week_range(fy_start_year(today), fy_week(today))
    sent = 0
    for u in ctx.t("Users").find(lambda u: u["status"] == "Active"):
        cu = _user_to_current(u)
        sheets = sheet_status_for_user(ctx, cu)
        if not sheets:
            continue
        sections = []
        for s in sheets:
            p = ctx.t("Practices").get(s["practice"])
            lines = []
            for c in s["campaigns"]:
                missing = [ph.upper() for ph in ("p1", "p2", "p3") if not c[ph]]
                state = "up to date ✓" if not missing else f"no rows this week for {', '.join(missing)}"
                lines.append(f"<li><b>{e(c['name'])}</b>: {e(state)}</li>")
            rejected = ((s.get("last_run") or {}).get("counts") or {}).get("rejected", 0)
            extra = f"<p style='color:#CC4437'>{rejected} row(s) were rejected at the last sync – see the Sync Message column.</p>" if rejected else ""
            sections.append(f"<h3 style='margin:16px 0 4px'>{e(p['name'] if p else s['practice'])}</h3>"
                            f"<p><a href='{e(s['sheet_url'])}'>Open your sheet</a></p><ul>{''.join(lines) or '<li>No active campaigns</li>'}</ul>{extra}")
        intro = _fmt(content["friday_intro"], fy_week=week_label, week_range=f"{first:%d %b} – {last:%d %b %Y}")
        body = f"<p>Hi {e(u['name'])},</p><p>{e(intro)}</p>{''.join(sections)}"
        subject = _fmt(content["friday_subject"], fy_week=week_label)
        if _send(ctx, "friday_reminder", [u["email"]], subject, body, f"friday:{today.isoformat()}:{u['user_id']}"):
            sent += 1
    return sent


def hypothesis_alert(ctx: Ctx, hypothesis_ids: list[str]) -> int:
    delivery = get_setting(ctx, "notification_delivery")
    if not delivery.get("hypothesis_alert"):
        return 0
    content = get_setting(ctx, "notification_content")
    hyps = [h for h in (ctx.t("Hypotheses").get(i) for i in hypothesis_ids) if h]
    if not hyps:
        return 0
    next_week = fy_week_label(ctx.today() + timedelta(days=7))
    users = list(ctx.t("Users").find(lambda u: u["status"] == "Active"))
    campaigns = {c["campaign_id"]: c for c in ctx.t("Campaigns").find()}
    practices = {p["code"]: p["name"] for p in ctx.t("Practices").find()}

    def block(h: dict[str, Any]) -> str:
        c = campaigns.get(h["campaign_id"], {})
        metric = (h.get("metric") or {}).get("metric", "defined by AI")
        return (f"<div style='border-left:3px solid #6A58D0;padding:6px 12px;margin:10px 0'><b>{e(practices.get(c.get('practice', ''), ''))}</b> · "
                f"{e(c.get('name', ''))} ({e(h['campaign_id'])})<br><b>{e(h['hypothesis_id'])}:</b> {e(h['statement'])}<br>"
                f"<span style='color:#46536E'>Metric: {e(str(metric))} · Source: {e(h['source'])}</span></div>")

    from app.services.users import _user_to_current

    n = 0
    intro = _fmt(content["hypothesis_intro"], next_fy_week=next_week)
    for u in users:
        # Alert every active user who can see the campaign's practice, never anyone outside it (practice scoping applies to email too).
        cu = _user_to_current(u)
        mine = [h for h in hyps if cu.has_practice(campaigns.get(h["campaign_id"], {}).get("practice", ""))]
        groups = [mine] if len(mine) > 5 else [[h] for h in mine]  # more than 5 at once → one combined email
        for grp in groups:
            first = grp[0]
            camp = campaigns.get(first["campaign_id"], {}).get("name", "")
            subject = _fmt(content["hypothesis_subject"], campaign=camp if len(grp) == 1 else f"{len(grp)} new hypotheses")
            body = f"<p>{e(intro)}</p>{''.join(block(h) for h in grp)}"
            if _send(ctx, "hypothesis_alert", [u["email"]], subject, body, f"hyp:{','.join(h['hypothesis_id'] for h in grp)}:{u['user_id']}", first["hypothesis_id"]):
                n += 1
    return n


def sync_failure(ctx: Ctx, source_id: str, message: str) -> None:
    if not get_setting(ctx, "notification_delivery").get("sync_failure"):
        return
    s = ctx.t("Data_Sources").get(source_id)
    u = ctx.t("Users").get(s["user_id"]) if s else None
    if not s or not u:
        return
    body = (f"<p>Hi {e(u['name'])},</p><p>Your data sheet couldn't be read: <b>{e(message)}</b></p>"
            f"<p><a href='{e(s['sheet_url'])}'>Open the sheet</a> and check the tabs and headers haven't been renamed.</p>")
    _send(ctx, "sync_failure", [u["email"]], "Your campaign data sheet couldn't be synced", body, f"syncfail:{source_id}:{ctx.today().isoformat()}", source_id)


def budget_alert(ctx: Ctx, level: str, pct: float) -> None:
    from app.auth.access import Role

    to = [u["email"] for u in ctx.t("Users").find(lambda u: u["status"] == "Active" and u["role"] in (Role.ADMIN.value, Role.P2M.value))]
    body = (f"<p>AI spend has reached <b>{pct}%</b> of the monthly budget (alert level {e(level)}%).</p>"
            "<p>Bulk AI jobs that would exceed the budget are blocked until an Administrator approves them.</p>")
    _send(ctx, "budget_alert", to, f"AI budget alert: {level}% reached", body, f"budget:{ctx.today():%Y-%m}:{level}")
