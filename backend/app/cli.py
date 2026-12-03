"""Operator commands. Run inside the api container, e.g.

    docker compose exec api python -m app.cli check-config
    docker compose exec api python -m app.cli bootstrap --admin-email it-admin@example.com

bootstrap is idempotent: it creates missing sheet tabs/columns, the standard practices and the first Administrator.
"""

from __future__ import annotations

import argparse
import sys

from app.core.config import get_settings

STANDARD_PRACTICES = [
    ("TMB", "TechMobius"), ("RET", "Retail"), ("REA", "Real Estate"), ("POI", "POI"), ("DSV", "Data Services"), ("DIG", "Digitization"),
    ("P2M", "P2M"),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-config", help="validate settings and reach Redis and the Google sheets")
    b = sub.add_parser("bootstrap", help="create sheet tabs, standard practices and the first Administrator")
    b.add_argument("--admin-email", required=True)
    args = ap.parse_args(argv)

    settings = get_settings()  # raises on unsafe production configuration
    from app.container import build_ctx
    from app.store.schema import CONFIG, LOGS, MASTER
    from app.store.tables import bootstrap_sheets, now_iso

    ctx = build_ctx(settings, inline=False)
    ctx.kv.set("cli:ping", "1", ttl_s=30)
    print("redis: ok")
    if args.cmd == "check-config":
        for name, sid in (("master", settings.sheets_master_id), ("config", settings.sheets_config_id), ("logs", settings.sheets_logs_id),
                          ("telemetry", settings.sheets_telemetry_id)):
            print(f"sheet {name}: {len(ctx.ws.sheet_tabs(sid))} tabs readable")
        print("configuration: ok")
        return 0

    for line in bootstrap_sheets(ctx.ws, {MASTER: settings.sheets_master_id, CONFIG: settings.sheets_config_id, LOGS: settings.sheets_logs_id}):
        print("sheets:", line)
    practices = ctx.t("Practices")
    for code, name in STANDARD_PRACTICES:
        if practices.get(code) is None:
            practices.insert({"code": code, "name": name, "description": "", "lead_user_ids": [], "active": True, "created_at": now_iso()})
            print("practice added:", code, name)
    email = args.admin_email.strip().lower()
    if not email.endswith("@" + settings.allowed_email_domain):
        print(f"refusing: {email} is not in {settings.allowed_email_domain}", file=sys.stderr)
        return 2
    from app.services.users import ensure_first_admin

    u = ensure_first_admin(ctx, email)
    print(f"administrator: {u['email']} ({u['user_id']}, {u['status']}) - sign in at {settings.base_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
