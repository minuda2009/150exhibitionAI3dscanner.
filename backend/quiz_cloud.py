"""HTTP client for the cloud quiz API.

The kiosk backend keeps the operator and sync tokens on the laptop. Browsers
only talk to local backend routes; they never receive these tokens.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

import httpx


class QuizCloudError(Exception):
    """A cloud quiz failure with enough detail for the operator screen."""

    def __init__(self, message: str, status: int = 0, body: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.body = body or {}


DRAW_FIELDS = (
    "hour",
    "mode",
    "entries_count",
    "winner_nickname",
    "winner_score",
    "winner_submitted_at",
    "drawn_at",
    "claim_window_ends_at",
    "claim_redeemed_at",
    "status",
    "redrawn_at",
)
ENTRY_FIELDS = ("nickname", "score", "total", "submitted_at")


def public_draw(draw: Any) -> Optional[Dict[str, Any]]:
    """Return only draw fields safe for the visitor screen and local cache."""
    if not isinstance(draw, dict):
        return None
    result = {key: draw.get(key) for key in DRAW_FIELDS}
    result["entries"] = [
        {key: entry.get(key) for key in ENTRY_FIELDS}
        for entry in (draw.get("entries") or [])
        if isinstance(entry, dict)
    ]
    return result


def cloud_settings(cfg: Dict[str, Any]) -> Dict[str, str]:
    quiz = cfg.get("quiz") or {}
    operator_token = os.environ.get("QUIZ_OPERATOR_TOKEN") or str(
        quiz.get("operator_token") or ""
    ).strip()
    sync_token = os.environ.get("QUIZ_SYNC_TOKEN") or str(quiz.get("sync_token") or "").strip()
    return {
        "base_url": str(quiz.get("public_url") or "").strip().rstrip("/"),
        "operator_token": operator_token,
        "sync_token": sync_token,
    }


class QuizCloudClient:
    def __init__(
        self,
        base_url: str,
        operator_token: str = "",
        sync_token: str = "",
        timeout_s: float = 10.0,
        transport: Optional[httpx.BaseTransport] = None,
    ):
        self.base_url = str(base_url or "").strip().rstrip("/")
        self.operator_token = str(operator_token or "").strip()
        self.sync_token = str(sync_token or "").strip()
        self.timeout_s = float(timeout_s)
        self.transport = transport

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        token: str = "",
        require_token: bool = True,
    ) -> Dict[str, Any]:
        if not self.base_url:
            raise QuizCloudError("Cloud quiz URL is not configured.", 503)
        if require_token and not token:
            raise QuizCloudError("Cloud quiz token is not configured.", 503)

        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            with httpx.Client(timeout=self.timeout_s, transport=self.transport) as client:
                response = client.request(
                    method,
                    f"{self.base_url}{path}",
                    headers=headers,
                    json=body,
                    params=params,
                )
        except httpx.TimeoutException as exc:
            raise QuizCloudError("The cloud quiz took too long to answer.", 0) from exc
        except httpx.HTTPError as exc:
            raise QuizCloudError("The cloud quiz is offline. Check the internet.", 0) from exc

        data: Any = {}
        if response.content:
            try:
                data = response.json()
            except ValueError:
                data = {}
        if not isinstance(data, dict):
            data = {}

        if response.status_code >= 400:
            detail = data.get("error") or data.get("detail") or f"Cloud quiz returned {response.status_code}."
            raise QuizCloudError(str(detail), response.status_code, data)
        return data

    def health(self) -> Dict[str, Any]:
        return self._request("GET", "/api/quiz/v2/health", require_token=False)

    def draw(self, hour: Optional[str] = None) -> Dict[str, Any]:
        body: Dict[str, Any] = {}
        if hour:
            body["hour"] = hour
        return self._request(
            "POST",
            "/api/quiz/v2/draw",
            body=body,
            token=self.operator_token,
        )

    def redraw(self, hour: str, reason: Optional[str] = None) -> Dict[str, Any]:
        body: Dict[str, Any] = {"hour": hour}
        if reason:
            body["reason"] = reason
        return self._request(
            "POST",
            "/api/quiz/v2/draw/redraw",
            body=body,
            token=self.operator_token,
        )

    def leaderboard(self, hour: Optional[str] = None) -> Dict[str, Any]:
        params = {"hour": hour} if hour else None
        return self._request(
            "GET",
            "/api/quiz/v2/leaderboard",
            params=params,
            require_token=False,
        )

    def verify_claim(self, code: str) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/api/quiz/v2/claim/verify",
            body={"code": code},
            token=self.operator_token,
        )

    def redeem_claim(
        self,
        code: str,
        idempotency_key: str,
        redeemed_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {"code": code, "idempotency_key": idempotency_key}
        if redeemed_at:
            body["redeemed_at"] = redeemed_at
        return self._request(
            "POST",
            "/api/quiz/v2/claim/redeem",
            body=body,
            token=self.operator_token,
        )

    def sync(self, since: Optional[str] = None) -> Dict[str, Any]:
        params = {"since": since} if since else None
        return self._request(
            "GET",
            "/api/quiz/v2/sync",
            params=params,
            token=self.sync_token,
        )


def client_from_config(
    cfg: Dict[str, Any],
    *,
    transport: Optional[httpx.BaseTransport] = None,
) -> QuizCloudClient:
    settings = cloud_settings(cfg)
    return QuizCloudClient(
        settings["base_url"],
        settings["operator_token"],
        settings["sync_token"],
        transport=transport,
    )
