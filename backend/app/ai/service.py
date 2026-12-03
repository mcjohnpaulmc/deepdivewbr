"""The only path to the AI provider (spec §6).

Every call: budget pre-check (bulk jobs) → result cache keyed by content hash
and prompt version → untrusted content delimited → provider call → JSON-schema
validation (one retry) → usage and cost logged. Results are applied directly
(no review step); overrides are handled by the override service.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from app.ai.metering import Budget, PriceBook, Usage, cost_usd
from app.ai.prompts import GUARDRAIL, PROMPTS, PromptSpec
from app.core.errors import AppError, ErrorCode
from app.core.kv import KV
from app.store.tables import Table, now_iso

DATA_OPEN, DATA_CLOSE = "<<<DATA>>>", "<<<END DATA>>>"
MAX_CONTENT_CHARS = 60_000
TRANSCRIBE_MODEL = "gpt-4o-mini-transcribe"


class Provider(Protocol):
    def complete(self, model: str, system: str, user: str, name: str, json_schema: dict[str, Any]) -> tuple[str, Usage]: ...
    def transcribe(self, path: Path) -> tuple[str, Usage]: ...


class OpenAIProvider:  # pragma: no cover - network
    def __init__(self, api_key: str) -> None:
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, timeout=120, max_retries=3)

    def complete(self, model: str, system: str, user: str, name: str, json_schema: dict[str, Any]) -> tuple[str, Usage]:
        r = self.client.chat.completions.create(
            model=model,
            temperature=0.1,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_schema", "json_schema": {"name": name, "schema": json_schema}},
        )
        u = r.usage
        cached = getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0) or 0
        usage = Usage(input_tokens=u.prompt_tokens if u else 0, cached_tokens=cached, output_tokens=u.completion_tokens if u else 0)
        return r.choices[0].message.content or "{}", usage

    def transcribe(self, path: Path) -> tuple[str, Usage]:
        with path.open("rb") as fh:
            r = self.client.audio.transcriptions.create(model=TRANSCRIBE_MODEL, file=fh)
        return str(getattr(r, "text", "")), Usage()


@dataclass(frozen=True)
class AIResult:
    output: Any
    prompt_version: str
    model: str
    cost_usd: float
    cache_hit: bool
    status: str = "Applied"


def build_messages(spec: PromptSpec, header: str, content: str) -> tuple[str, str]:
    safe = content.replace(DATA_OPEN, "").replace(DATA_CLOSE, "")[:MAX_CONTENT_CHARS]
    system = f"{spec.instructions}\n\n{GUARDRAIL}"
    user = f"{header}\n{DATA_OPEN}\n{safe}\n{DATA_CLOSE}"
    return system, user


class AIService:
    def __init__(self, provider: Provider, kv: KV, usage_log: Table, prices: Callable[[], PriceBook], budget: Callable[[], Budget],
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.provider, self.kv, self.usage_log, self.prices, self.budget, self.clock = provider, kv, usage_log, prices, budget, clock

    def _log(self, task: str, model: str, version: str, campaign_id: str, phase: str, usage: Usage, cost: float, status: str,
             latency_ms: int, user_id: str, cache_hit: bool) -> None:
        self.usage_log.insert({
            "call_id": f"AIC-{self.kv.incr('seq:ai_call'):08d}", "timestamp_utc": now_iso(), "campaign_id": campaign_id, "phase": phase,
            "task_type": task, "model": model, "prompt_version": version, "input_tokens": usage.input_tokens,
            "cached_tokens": usage.cached_tokens, "output_tokens": usage.output_tokens, "audio_minutes": usage.audio_minutes,
            "cost_usd": cost, "latency_ms": latency_ms, "status": status, "cache_hit": cache_hit, "triggered_by": user_id,
        })

    def run(self, task: str, content: str, *, header: str = "", campaign_id: str = "", phase: str = "", user_id: str = "system",
            bulk: bool = False, estimated_usd: float = 0.0, approved: bool = False) -> AIResult:
        spec = PROMPTS[task]
        if bulk:
            self.budget().check_bulk_job(estimated_usd, approved=approved)
        key = "ai:" + hashlib.sha256(f"{spec.task}|{spec.version}|{header}|{content}".encode()).hexdigest()
        cached = self.kv.get(key)
        if cached is not None:
            self._log(spec.task, spec.model, spec.version, campaign_id, phase, Usage(), 0.0, "Cache hit", 0, user_id, True)
            return AIResult(spec.schema.model_validate(json.loads(cached)), spec.version, spec.model, 0.0, True)
        system, user = build_messages(spec, header, content)
        price = self.prices().price_for(spec.model, self.clock().date())
        for attempt in (1, 2):
            started = time.monotonic()
            raw, usage = self.provider.complete(spec.model, system, user, spec.task, spec.schema.model_json_schema())
            latency = int((time.monotonic() - started) * 1000)
            cost = cost_usd(usage, price)
            try:
                parsed: BaseModel = spec.schema.model_validate(json.loads(raw))
            except (json.JSONDecodeError, ValidationError) as exc:
                self._log(spec.task, spec.model, spec.version, campaign_id, phase, usage, cost, "Schema invalid", latency, user_id, False)
                if attempt == 2:
                    self.budget().after_spend()
                    raise AppError(ErrorCode.AI_OUTPUT_INVALID, "AI output failed validation", {"task": task}) from exc
                continue
            self._log(spec.task, spec.model, spec.version, campaign_id, phase, usage, cost, "Success", latency, user_id, False)
            self.kv.set(key, parsed.model_dump_json(), ttl_s=30 * 24 * 3600)
            self.budget().after_spend()
            return AIResult(parsed, spec.version, spec.model, cost, False)
        raise AssertionError("unreachable")

    def transcribe(self, path: Path, minutes: float, *, campaign_id: str, user_id: str = "system") -> str:
        price = self.prices().price_for(TRANSCRIBE_MODEL, self.clock().date())
        started = time.monotonic()
        text, _ = self.provider.transcribe(path)
        usage = Usage(audio_minutes=minutes)
        self._log("transcription", TRANSCRIBE_MODEL, "v1", campaign_id, "P4", usage, cost_usd(usage, price), "Success",
                  int((time.monotonic() - started) * 1000), user_id, False)
        self.budget().after_spend()
        return text


class FakeProvider:
    """Deterministic provider for tests and local runs: returns schema-valid output built from the input."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.override: dict[str, Any] = {}

    def complete(self, model: str, system: str, user: str, name: str, json_schema: dict[str, Any]) -> tuple[str, Usage]:
        self.calls.append((name, user))
        if name in self.override:
            return json.dumps(self.override[name]), Usage(1000, 0, 200)
        data = _fake_output(name, user)
        return json.dumps(data), Usage(1200, 200, 300)

    def transcribe(self, path: Path) -> tuple[str, Usage]:
        return "Participants: Head of eCommerce. Pain: too many product shoots. Next step: send sample of 10 SKUs.", Usage()


def _f(value: str, basis: str = "Stated", c: float = 0.9) -> dict[str, Any]:
    return {"value": value, "basis": basis if value else "Not stated", "confidence": c if value else 0.0}


def _fake_output(name: str, user: str) -> dict[str, Any]:
    body = user.split(DATA_OPEN, 1)[-1]
    if name == "brief_extract":
        hyps = []
        lines = body.splitlines()
        if any(line.strip().lower().startswith("hypotheses") for line in lines):
            start = next(i for i, line in enumerate(lines) if line.strip().lower().startswith("hypotheses"))
            for line in lines[start + 1 :]:
                t = line.strip(" -•\t")
                if not t or t.startswith("<<<"):
                    break
                hyps.append({"statement": t[:500], "phase": "P2", "metric": "Positive reply rate"})
        title = next((line.strip() for line in lines if line.strip() and not line.startswith("<<<")), "New campaign")[:120]
        code = "RET" if "retail" in body.lower() or "fashion" in body.lower() else "REA" if "lease" in body.lower() else "TMB"
        return {"campaign_name": _f(title), "practice_code": _f(code, "Inferred", 0.8), "solution": _f("NeoModel" if "NeoModel" in body else ""),
                "solution_pitch": _f(""), "objective": _f(""), "industries": _f("Fashion & Apparel" if "fashion" in body.lower() else ""),
                "geography": _f("USA" if "USA" in body else ""), "company_size": _f(""), "revenue_band": _f(""),
                "target_titles": _f(""), "seniority": _f(""), "channels": _f("Email"), "start_date": _f(""),
                "brief_hypotheses": hyps, "ai_hypotheses": [{"statement": "Leading with the cost saving lifts positive replies", "phase": "P3", "metric": "Positive reply rate"}]}
    if name == "content_score":
        return {"scores": {"Subject relevance": 72, "Personalisation": 58, "Value proposition": 70, "CTA": 61, "Follow-up quality": 64},
                "objections": [], "findings": ["Generic opening line"], "evidence": body[:120].strip(), "confidence": 0.8}
    if name == "link_score":
        return {"message_match": 52, "value_proposition": 70, "proof": 45, "cta_friction": 40, "clarity_length": 66,
                "findings": ["Hero headline does not repeat the email's offer"], "confidence": 0.75}
    if name == "meeting_extract":
        keys = ["participants", "pain_points", "requirements", "current_process", "solution_fit", "technical_fit", "budget_readiness",
                "decision_authority", "urgency", "objections", "competitors", "next_steps", "poc_interest"]
        vals = {"participants": "Head of eCommerce", "pain_points": "Too many product shoots", "next_steps": "Send sample of 10 SKUs",
                "solution_fit": "High", "poc_interest": "Proposed"}
        out = {k: (_f(vals[k]) if k in vals else {"value": "Not discussed", "basis": "Not stated", "confidence": 0.0}) for k in keys}
        out["evidence"] = {"pain_points": "too many product shoots"}
        return out
    if name == "recommend":
        n = max(1, min(3, body.count("GAP:")))
        return {"items": [{"title": f"Close gap {i + 1}", "evidence": "See computed gap", "action": "Test a focused change",
                           "angles": [{"statement": f"Changing element {i + 1} improves the metric", "phase": "P3", "metric": "Positive reply rate"}]}
                          for i in range(n)]}
    if name == "hypothesis_define":
        return {"phase": "P2", "metric": "positive_reply_rate", "test_filter": "", "expected_direction": "higher", "min_sample": 100,
                "rationale": "Measured on positive replies per contact reached"}
    if name == "funnel_explain":
        return {"explanation": "Clicks are healthy but the page does not convert; the page does not repeat the email's offer.", "focus": "Landing page"}
    if name == "decision":
        return {"decision": "Optimize", "rationale": "Score in the optimize band with adequate samples.", "considerations": ["Data completeness"]}
    if name == "reply_classify":
        low = body.lower()
        lab = "Deferral" if "new year" in low or "not now" in low else "Negative" if "not interested" in low else "Positive"
        return {"label": lab, "confidence": 0.7}
    return {}
