import asyncio
import importlib
import json
import sys

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.openclaw_bridge import OpenClawBridge, OpenClawBridgeUnavailable


def hermes_settings(tmp_path, **overrides):
    values = {
        "openclaw_transport": "hermes",
        "hermes_base_url": "https://hermes.internal/",
        "hermes_api_key": "h" * 32,
        "hermes_session_state_path": str(tmp_path / "hermes-session.json"),
        "openclaw_session_state_path": str(tmp_path / "openclaw-session.json"),
        "proxy_bearer_token": "p" * 32,
    }
    return Settings(_env_file=None, **(values | overrides))


def test_hermes_request_session_reset_and_restart(tmp_path):
    requests = []
    settings = hermes_settings(tmp_path)
    openclaw_state = tmp_path / "openclaw-session.json"
    openclaw_state.write_text("unchanged", encoding="utf-8")

    def upstream(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [{
            "message": {"content": "Καμπέρα", "reasoning_content": "not for client"},
            "finish_reason": "stop",
        }]})

    async def scenario():
        bridge = OpenClawBridge(settings, httpx.MockTransport(upstream))
        await bridge.start()
        try:
            assert await bridge.ask("First") == "Καμπέρα"
            await bridge.reset_session()
            await bridge.ask("Second")
        finally:
            await bridge.stop()
        bridge = OpenClawBridge(settings, httpx.MockTransport(upstream))
        await bridge.start()
        try:
            await bridge.ask("Third")
        finally:
            await bridge.stop()

    asyncio.run(scenario())
    assert str(requests[0].url) == "https://hermes.internal/v1/chat/completions"
    assert requests[0].headers["Authorization"] == f"Bearer {'h' * 32}"
    assert json.loads(requests[0].content) == {
        "model": "hermes-agent",
        "messages": [{"role": "user", "content": "First"}],
        "stream": False,
    }
    first, second, third = [r.headers["X-Hermes-Session-Id"] for r in requests]
    assert first != second == third
    assert openclaw_state.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.parametrize("reason", ["error", "cancelled"])
def test_hermes_terminal_failure_is_not_an_answer(tmp_path, reason):
    def upstream(_):
        return httpx.Response(200, json={"choices": [{
            "finish_reason": reason, "message": {"content": "diagnostic text"},
        }]})

    async def scenario():
        bridge = OpenClawBridge(hermes_settings(tmp_path), httpx.MockTransport(upstream))
        await bridge.start()
        try:
            with pytest.raises(OpenClawBridgeUnavailable, match="did not complete"):
                await bridge.ask("Hello")
        finally:
            await bridge.stop()

    asyncio.run(scenario())


def test_hermes_requires_its_own_token_and_origin(tmp_path):
    with pytest.raises(ValidationError, match="HERMES_API_KEY"):
        hermes_settings(tmp_path, hermes_api_key="", openclaw_gateway_token="g" * 32)
    with pytest.raises(ValidationError, match="HERMES_BASE_URL"):
        hermes_settings(tmp_path, hermes_base_url="https://hermes.internal/v1")


def test_hermes_proxy_modes(monkeypatch, tmp_path):
    settings = hermes_settings(tmp_path, location_context_enabled=True)
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setenv("HA_OFFLINE_CONFIG_PATH", str(tmp_path / "missing.json"))
    monkeypatch.delitem(sys.modules, "app.main", raising=False)
    main = importlib.import_module("app.main")
    auth = {"Authorization": f"Bearer {'p' * 32}"}
    upstream = []

    def handler(request):
        upstream.append(request)
        return httpx.Response(502, json={"error": "diagnostic"})

    main.bridge._transport = httpx.MockTransport(handler)

    async def offline(text):
        return "Handled locally" if text == "local test" else None

    monkeypatch.setattr(main.offline_router, "execute_if_matched", offline)
    try:
        with TestClient(main.app) as client:
            assert client.get("/healthz").json()["transport"] == "hermes"
            assert client.get("/v1/location", headers=auth).status_code == 409
            assert client.post("/v1/session/reset").status_code == 401
            assert client.post("/v1/session/reset", headers=auth).status_code == 200
            url = "/v1/chat/completions"
            for text in ("/new", "local test"):
                response = client.post(url, headers=auth, json={
                    "messages": [{"role": "user", "content": text}],
                })
                assert response.status_code == 200
            assert upstream == []
            response = client.post(url, headers=auth, json={
                "messages": [{"role": "user", "content": "other"}],
            })
            assert response.status_code == 503
            assert response.json()["detail"] == "Hermes transport is unavailable"
            assert len(upstream) == 1
            assert upstream[0].url.host == "hermes.internal"
    finally:
        sys.modules.pop("app.main", None)
        get_settings.cache_clear()
