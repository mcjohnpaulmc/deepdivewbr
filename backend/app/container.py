"""Builds the service context once per process (API worker, Celery worker or beat)."""

from __future__ import annotations

import threading
from typing import Any

from app.ai.service import AIService, FakeProvider, OpenAIProvider
from app.core.config import Settings, get_settings
from app.core.kv import KV, make_redis
from app.services.common import Ctx, budget, price_book
from app.store.google import FakeWorkspace, GoogleWorkspace
from app.store.schema import CONFIG, LOGS, MASTER
from app.store.tables import Store

_ctx: Ctx | None = None
_lock = threading.Lock()


def build_ctx(settings: Settings, *, inline: bool | None = None) -> Ctx:
    kv = KV(make_redis(settings.redis_url))
    dev = settings.dev_mode or settings.environment == "test"
    if dev and not settings.google_service_account_json.get_secret_value():
        ws: Any = FakeWorkspace()
        store = Store.memory()
    else:  # pragma: no cover - needs Google credentials
        ws = GoogleWorkspace(settings.google_service_account_json.get_secret_value(), settings.mail_sender)
        books = {MASTER: settings.sheets_master_id, CONFIG: settings.sheets_config_id, LOGS: settings.sheets_logs_id}
        store = Store.sheets(ws, kv, books, settings.sheets_telemetry_id)
    key = settings.openai_api_key.get_secret_value()
    provider: Any = OpenAIProvider(key) if key else FakeProvider()
    if not key and settings.is_production:
        raise RuntimeError("CI_OPENAI_API_KEY must be set in production")
    ctx = Ctx(settings=settings, store=store, kv=kv, ws=ws, ai=None)  # type: ignore[arg-type]
    ctx.ai = AIService(provider, kv, store.t("AI_Usage_Log"), lambda: price_book(ctx), lambda: budget(ctx))
    if settings.s3_bucket:  # pragma: no cover - AWS
        import boto3

        ctx.s3 = boto3.client("s3", region_name=settings.aws_region)
    use_inline = dev if inline is None else inline
    if use_inline:
        from app.workers.tasks import inline_enqueue

        ctx.enqueue = inline_enqueue(ctx)
    else:  # pragma: no cover - production queue
        def enqueue(name: str, kwargs: dict[str, Any]) -> None:
            from app.workers.celery_app import celery_enqueue

            celery_enqueue(name, kwargs)

        ctx.enqueue = enqueue
    from app.services.users import ensure_default_practices

    ensure_default_practices(ctx)
    return ctx


def get_ctx() -> Ctx:
    global _ctx
    if _ctx is None:
        with _lock:
            if _ctx is None:
                _ctx = build_ctx(get_settings())
                if _ctx.settings.dev_mode:
                    from app.dev import seed

                    seed(_ctx)
    return _ctx


def set_ctx(ctx: Ctx | None) -> None:
    global _ctx
    _ctx = ctx
