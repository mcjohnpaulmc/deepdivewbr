"""Celery worker and scheduler (beat). All times are IST (Asia/Kolkata).

Run:  celery -A app.workers.celery_app worker  /  celery -A app.workers.celery_app beat
"""

from __future__ import annotations

import logging
import ssl
from typing import Any

from celery import Celery
from celery.schedules import crontab

from app.container import get_ctx
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.logging import configure_logging
from app.workers import tasks

configure_logging()
log = logging.getLogger(__name__)
_s = get_settings()

celery = Celery("ci", broker=_s.redis_url or "memory://", backend=None)
if _s.redis_url.startswith("rediss://"):  # ElastiCache in-transit encryption: verify the server certificate
    celery.conf.broker_use_ssl = {"ssl_cert_reqs": ssl.CERT_REQUIRED}
celery.conf.update(
    task_serializer="json", accept_content=["json"], result_serializer="json", timezone=_s.timezone, enable_utc=True,
    task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1, task_time_limit=3600, task_soft_time_limit=3300,
    broker_transport_options={"visibility_timeout": 4000}, worker_max_tasks_per_child=200,
    beat_schedule={
        "telemetry-flush": {"task": "ci.run", "schedule": 60.0, "args": ["telemetry_flush", {}]},
        "daily-sync": {"task": "ci.run", "schedule": crontab(hour=20, minute=0), "args": ["sync_all", {}]},
        "friday-sync": {"task": "ci.run", "schedule": crontab(hour=14, minute=0, day_of_week="fri"), "args": ["sync_all", {}]},
        "friday-reminder": {"task": "ci.run", "schedule": crontab(hour=11, minute=0), "args": ["friday_reminder", {}]},
        "nightly-recompute": {"task": "ci.run", "schedule": crontab(hour=2, minute=0), "args": ["recompute_all", {}]},
        "nightly-backup": {"task": "ci.run", "schedule": crontab(hour=3, minute=0), "args": ["backup", {}]},
        "admin-digest": {"task": "ci.run", "schedule": crontab(hour=9, minute=0), "args": ["admin_digest", {}]},
        "retention": {"task": "ci.run", "schedule": crontab(hour=4, minute=0, day_of_month=1), "args": ["retention", {}]},
    },
)

DEBOUNCE_S = {"recompute_campaign": 90}


def celery_enqueue(name: str, kwargs: dict[str, Any]) -> None:
    if name not in tasks.REGISTRY:
        raise ValueError(f"unknown task {name}")
    delay = DEBOUNCE_S.get(name, 0)
    if delay:
        ctx = get_ctx()
        key = f"debounce:{name}:{sorted(kwargs.items())}"
        if not ctx.kv.set_if_absent(key, "1", delay):
            return  # an identical job is already scheduled
    celery.send_task("ci.run", args=[name, kwargs], countdown=delay)


@celery.task(name="ci.run", bind=True, max_retries=3, default_retry_delay=120)
def run(self: Any, name: str, kwargs: dict[str, Any]) -> Any:
    ctx = get_ctx()
    try:
        return tasks.run(ctx, name, kwargs)
    except AppError as exc:
        log.warning("task_error", extra={"fields": {"task": name, "code": exc.code, "message": exc.message}})
        if exc.code.value == "UPSTREAM_UNAVAILABLE":
            raise self.retry(exc=exc) from exc
        return {"error": exc.message}
