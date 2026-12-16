"""Observe authentication operations without exposing credentials or tokens."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any, TypeVar

from .api import PyGruenbeckCloud
from .runtime_debug import debug_snapshot

_T = TypeVar("_T")


async def _observe_auth(label: str, operation: Awaitable[_T]) -> _T:
    """Report every attempt and preserve its return value or exception."""
    debug_snapshot(label, lambda: {"status": "started"})
    try:
        result = await operation
    except asyncio.CancelledError:
        debug_snapshot(label, lambda: {"status": "cancelled"})
        raise
    except Exception as err:
        error_type = type(err).__name__
        debug_snapshot(
            label, lambda: {"status": "failed", "error_type": error_type}
        )
        raise
    if result is False:
        debug_snapshot(label, lambda: {"status": "failed", "reason": "returned_false"})
    else:
        debug_snapshot(label, lambda: {"status": "succeeded"})
    return result


class DiagnosticGruenbeckCloud(PyGruenbeckCloud):
    """Observe the existing authentication flow, not ordinary token reuse."""

    async def login(self) -> bool:
        """Report initial login or reauthentication, including rejected login."""
        return await _observe_auth("cloud login", super().login())

    async def _login_step4(
        self, auth_data: dict[str, str], code: str, code_verifier: str
    ) -> dict[str, Any]:
        """Observe the authorization-code token exchange separately."""
        return await _observe_auth(
            "login token exchange", super()._login_step4(auth_data, code, code_verifier)
        )

    async def _refresh_web_token(self) -> bool:
        """Observe actual access-token renewal, not cached-token reads."""
        return await _observe_auth("access token refresh", super()._refresh_web_token())

    async def _start_ws_negotiation(self, access_token: str) -> list[str]:
        """Observe the WebSocket token request."""
        return await _observe_auth(
            "websocket token request", super()._start_ws_negotiation(access_token)
        )

    async def _get_ws_connection_id(self, ws_access_token: str) -> str:
        """Observe the second SignalR negotiation step."""
        return await _observe_auth(
            "websocket connection negotiation",
            super()._get_ws_connection_id(ws_access_token),
        )
