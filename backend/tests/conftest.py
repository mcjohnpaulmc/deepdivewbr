from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.deps import start_session_clock
from app.container import build_ctx, set_ctx
from app.core.config import Settings
from app.core.security import SessionManager
from app.dev import seed
from app.main import create_app
from app.services.common import Ctx


@pytest.fixture()
def ctx() -> Ctx:
    s = Settings(environment="test", base_url="http://testserver", openai_api_key="")
    c = build_ctx(s, inline=True)
    seed(c)
    set_ctx(c)
    return c


@pytest.fixture()
def app(ctx: Ctx) -> Any:
    return create_app(ctx)


class Client:
    def __init__(self, app: Any, ctx: Ctx, user_id: str | None) -> None:
        self.c = TestClient(app, base_url="http://testserver")
        self.csrf = ""
        if user_id:
            u = ctx.t("Users").get(user_id)
            token, self.csrf = SessionManager(ctx.settings.session_secret.get_secret_value(), 60).issue(user_id, int(u["session_version"]))
            start_session_clock(ctx, self.csrf)
            self.c.cookies.set(ctx.settings.session_cookie_name, token)

    def get(self, url: str, **kw: Any) -> Any:
        return self.c.get(url, **kw)

    def _h(self, kw: dict[str, Any]) -> dict[str, Any]:
        h = dict(kw.pop("headers", {}) or {})
        h.setdefault("X-CSRF-Token", self.csrf)
        h.setdefault("Origin", "http://testserver")
        return h

    def post(self, url: str, **kw: Any) -> Any:
        return self.c.post(url, headers=self._h(kw), **kw)

    def put(self, url: str, **kw: Any) -> Any:
        return self.c.put(url, headers=self._h(kw), **kw)

    def patch(self, url: str, **kw: Any) -> Any:
        return self.c.patch(url, headers=self._h(kw), **kw)

    def delete(self, url: str, **kw: Any) -> Any:
        return self.c.delete(url, headers=self._h(kw), **kw)


@pytest.fixture()
def as_user(app: Any, ctx: Ctx) -> Any:
    def make(user_id: str | None) -> Client:
        return Client(app, ctx, user_id)

    return make


ADMIN, P2M, SALES_DSV, SALES_RET, MKT, SBH, SALES_REA = (f"USR-00000{i}" for i in range(1, 8))
