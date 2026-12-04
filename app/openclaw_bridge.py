import asyncio
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings


logger = logging.getLogger(__name__)


class OpenClawBridgeUnavailable(RuntimeError):
    """Raised when the OpenClaw Gateway cannot serve a request."""


class OpenClawBridgeTimeout(TimeoutError):
    """Raised when an OpenClaw agent turn exceeds the configured timeout."""


class OpenClawBridge:
    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._hermes = settings.openclaw_transport == "hermes"
        self.backend = "Hermes" if self._hermes else "OpenClaw"
        self._base_user = "even-homebuddy-hermes" if self._hermes else settings.openclaw_session_user
        self._session_user = self._base_user
        self._state_path = Path(
            settings.hermes_session_state_path if self._hermes else settings.openclaw_session_state_path
        )

    @property
    def ready(self) -> bool:
        return self._client is not None

    @property
    def session_user(self) -> str:
        return self._session_user

    async def start(self) -> None:
        self._session_user = self._load_session_user()
        if self._hermes and self._session_user == self._base_user:
            await self.reset_session()
        settings = self.settings
        self._client = httpx.AsyncClient(
            base_url=settings.hermes_base_url if self._hermes else settings.openclaw_base_url,
            headers={
                "Authorization": (
                    f"Bearer {settings.hermes_api_key if self._hermes else settings.openclaw_gateway_token}"
                ),
                "Content-Type": "application/json",
            },
            timeout=settings.hermes_timeout_seconds if self._hermes else settings.openclaw_timeout_seconds,
            trust_env=not self._hermes,
            transport=self._transport,
        )
        logger.info("Direct %s bridge configured", self.backend)

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def ask(self, text: str) -> str:
        if self._client is None:
            raise OpenClawBridgeUnavailable(
                f"Direct {self.backend} bridge is not ready"
            )

        async with self._lock:
            return await self._ask_locked(text)

    async def reset_session(self) -> None:
        """Rotate and persist the selected backend's conversation identity."""
        async with self._lock:
            session_user = str(uuid.uuid4()) if self._hermes else f"{self._base_user}:{uuid.uuid4()}"
            try:
                self._store_session_user(session_user)
            except OSError as error:
                raise OpenClawBridgeUnavailable(
                    f"Could not persist the new {self.backend} session: {error}"
                ) from error
            self._session_user = session_user
            logger.info("Direct %s conversation session rotated", self.backend)

    async def _ask_locked(self, text: str) -> str:
        assert self._client is not None

        request_body = {
            "model": self.settings.hermes_model if self._hermes else self.settings.openclaw_agent,
            "messages": [{"role": "user", "content": text}],
            "stream": False,
        }
        headers = None
        if self._hermes:
            headers = {"X-Hermes-Session-Id": self._session_user}
        else:
            request_body["user"] = self._session_user
        try:
            response = await self._client.post(
                "/v1/chat/completions",
                json=request_body,
                headers=headers,
            )
            response.raise_for_status()
        except httpx.TimeoutException as error:
            raise OpenClawBridgeTimeout(
                f"{self.backend} agent response timed out"
            ) from error
        except httpx.HTTPStatusError as error:
            raise OpenClawBridgeUnavailable(
                f"{self.backend} returned HTTP {error.response.status_code}"
            ) from error
        except httpx.RequestError as error:
            raise OpenClawBridgeUnavailable(
                f"{self.backend} request failed: {type(error).__name__}"
            ) from error

        try:
            payload = response.json()
            choice = payload["choices"][0]
            if self._hermes and choice.get("finish_reason") in {"error", "cancelled"}:
                raise OpenClawBridgeUnavailable("Hermes did not complete the turn")
            content = choice["message"]["content"]
        except (AttributeError, KeyError, IndexError, TypeError, ValueError) as error:
            raise OpenClawBridgeUnavailable(
                f"{self.backend} returned an invalid completion"
            ) from error

        answer = _completion_text(content)
        if not answer:
            raise OpenClawBridgeUnavailable(
                f"{self.backend} returned an empty completion"
            )
        return answer

    def _load_session_user(self) -> str:
        path = self._state_path
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return self._base_user
        except (OSError, json.JSONDecodeError) as error:
            logger.warning(
                "Ignoring unreadable session state path=%s error=%s",
                path,
                error,
            )
            return self._base_user

        if not isinstance(payload, dict):
            return self._base_user
        if payload.get("base") != self._base_user:
            return self._base_user
        session_user = payload.get("user")
        if not isinstance(session_user, str) or not session_user.strip():
            return self._base_user
        if len(session_user) > 256:
            return self._base_user
        if self._hermes:
            try:
                return str(uuid.UUID(session_user))
            except ValueError:
                return self._base_user
        return session_user

    def _store_session_user(self, session_user: str) -> None:
        path = self._state_path
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_text(
            json.dumps(
                {
                    "version": 1,
                    "base": self._base_user,
                    "user": session_user,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)


def _completion_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""

    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") not in {"text", "output_text"}:
            continue
        text = item.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
    return "\n".join(parts)
