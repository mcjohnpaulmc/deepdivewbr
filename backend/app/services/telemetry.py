"""User activity telemetry (spec §4.15). Events are queued in Redis and flushed to the telemetry spreadsheet every minute.

No message content, reply text or other sensitive data is ever recorded. IP
addresses are truncated (last octet / last 80 bits removed) at capture time.
"""

from __future__ import annotations

import ipaddress
import json
import secrets
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from app.auth.access import CurrentUser
from app.services.common import Ctx
from app.store.tables import now_iso

CATEGORIES = {"Authentication", "Navigation", "Data", "Analysis", "Administration", "AI"}
ROUTE_CATEGORY = [
    ("/api/v1/auth", "Authentication"), ("/api/v1/admin", "Administration"), ("/api/v1/settings", "Administration"),
    ("/api/v1/data-sources", "Data"), ("/api/v1/uploads", "Data"), ("/api/v1/reports", "Data"), ("/api/v1/overrides", "Analysis"),
    ("/api/v1/hypotheses", "Analysis"), ("/api/v1/recommendations", "Analysis"), ("/api/v1/decisions", "Analysis"), ("/api/v1/campaigns", "Analysis"),
]


def truncate_ip(ip: str) -> str:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ""
    net = ipaddress.ip_network(f"{a}/{24 if a.version == 4 else 48}", strict=False)
    return str(net.network_address)


def record(ctx: Ctx, user: CurrentUser | None, category: str, event: str, *, route: str = "", entity: str = "", campaign_id: str = "",
           outcome: str = "OK", duration_ms: int = 0, ip: str = "", ua: str = "", email: str = "") -> None:
    ev = {"event_id": secrets.token_hex(8), "at": now_iso(), "user_id": user.user_id if user else "", "email": user.email if user else email[:120],
          "role": user.role.value if user else "", "practices": ",".join(user.practices) if user and user.practices != "ALL" else ("ALL" if user else ""),
          "session_id": user.session_id if user else "", "category": category if category in CATEGORIES else "Navigation",
          "event": event[:200], "route": route[:200], "entity": entity[:80], "campaign_id": campaign_id[:40], "outcome": outcome[:20],
          "duration_ms": int(max(0, min(duration_ms, 30 * 60 * 1000))), "ip": truncate_ip(ip), "ua": _ua_family(ua)}
    ctx.kv.push("telemetry", json.dumps(ev))


def _ua_family(ua: str) -> str:
    u = ua.lower()
    browser = next((b for b in ("edg", "chrome", "firefox", "safari") if b in u), "other")
    os_ = next((o for o in ("windows", "mac os", "android", "iphone", "linux") if o in u), "other")
    return f"{browser.replace('edg', 'edge')}/{os_}"


def flush(ctx: Ctx) -> int:
    items = ctx.kv.pop_all("telemetry")
    events = []
    for i in items:
        try:
            events.append(json.loads(i))
        except json.JSONDecodeError:
            continue
    if events:
        try:
            ctx.store.telemetry.append(events)
        except Exception:
            for e in events:  # keep them for the next flush rather than losing them
                ctx.kv.push("telemetry", json.dumps(e, default=str))
            raise
    return len(events)


def category_for(path: str, method: str) -> str | None:
    if method == "GET":
        return None  # page views come from the client; GET API calls would be noise
    for prefix, cat in ROUTE_CATEGORY:
        if path.startswith(prefix):
            return cat
    return "Data"


def summary(ctx: Ctx) -> dict[str, Any]:
    cached = ctx.kv.get("telemetry:summary")
    if cached:
        return dict(json.loads(cached))
    flush(ctx)
    events = ctx.store.telemetry.read(months=2)
    now = datetime.now(UTC)

    def since(days: int) -> list[dict[str, Any]]:
        cutoff = (now - timedelta(days=days)).isoformat()
        return [e for e in events if str(e.get("at", "")) >= cutoff and e.get("user_id")]

    d1, d7, d30 = since(1), since(7), since(30)
    by_day: dict[str, set[str]] = defaultdict(set)
    for ev in since(14):
        by_day[str(ev["at"])[:10]].add(ev["user_id"])
    durations = [int(ev.get("duration_ms") or 0) for ev in d30 if ev.get("event", "").startswith("Viewed")]
    users: dict[str, dict[str, Any]] = {}
    for ev in d30:
        u = users.setdefault(ev["user_id"], {"user_id": ev["user_id"], "email": ev["email"], "role": ev["role"], "sessions": set(), "time_ms": 0,
                                             "last": ""})
        u["sessions"].add(ev.get("session_id"))
        u["time_ms"] += int(ev.get("duration_ms") or 0)
        u["last"] = max(u["last"], ev["at"]) if ev["category"] == "Authentication" else u["last"]
    out = {
        "active_today": len({e["user_id"] for e in d1}), "wau": len({e["user_id"] for e in d7}), "mau": len({e["user_id"] for e in d30}),
        "avg_screen_ms": int(sum(durations) / len(durations)) if durations else 0,
        "failed_signins_7d": sum(1 for e in events if e.get("category") == "Authentication" and e.get("outcome") != "OK"
                                 and str(e.get("at")) >= (now - timedelta(days=7)).isoformat()),
        "per_day": sorted((d, len(u)) for d, u in by_day.items()),
        "by_category": Counter(e["category"] for e in d30).most_common(),
        "screens": Counter(e["route"] for e in d30 if str(e.get("event", "")).startswith("Viewed")).most_common(12),
        "users": [{**u, "sessions": len(u["sessions"]), "time_min": round(u["time_ms"] / 60000)} for u in users.values()],
    }
    ctx.kv.set("telemetry:summary", json.dumps(out, default=str), ttl_s=300)
    return out


def events(ctx: Ctx, category: str = "", user_id: str = "", campaign_id: str = "", outcome: str = "", months: int = 1,
           page: int = 1, page_size: int = 100) -> dict[str, Any]:
    flush(ctx)
    rows = ctx.store.telemetry.read(months=max(1, min(12, months)))
    rows = [r for r in rows if (not category or r.get("category") == category) and (not user_id or r.get("user_id") == user_id)
            and (not campaign_id or r.get("campaign_id") == campaign_id) and (not outcome or r.get("outcome") == outcome)]
    rows.sort(key=lambda r: str(r.get("at")), reverse=True)
    page_size = max(1, min(page_size, 500))
    start = (max(1, page) - 1) * page_size
    return {"items": rows[start : start + page_size], "total": len(rows), "page": page, "page_size": page_size}


def detect_alerts(ctx: Ctx) -> list[str]:
    """Admin digest items: repeated failed sign-ins and unusual export volume."""
    evs = ctx.store.telemetry.read(months=1)
    now = datetime.now(UTC)
    alerts = []
    recent = [e for e in evs if str(e.get("at")) >= (now - timedelta(minutes=15)).isoformat()]
    fails = Counter(e.get("email") or e.get("ip") for e in recent if e.get("category") == "Authentication" and e.get("outcome") != "OK")
    alerts += [f"{n} failed sign-ins in 15 min for {who}" for who, n in fails.items() if n >= 5]
    exports = Counter(e.get("user_id") for e in evs if "export" in str(e.get("event", "")).lower()
                      and str(e.get("at")) >= (now - timedelta(days=1)).isoformat())
    alerts += [f"{n} exports in 24 h by {uid}" for uid, n in exports.items() if n > 20]
    return alerts
