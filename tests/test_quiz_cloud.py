"""Tests for the cloud quiz HTTP client and secret-safe config."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

import backend.server as server
from backend.quiz_cloud import QuizCloudClient, QuizCloudError, cloud_settings, client_from_config
from scanner.common import load_config


def _write_config(tmp_path: Path) -> Path:
    cfg = json.loads(Path("config.json").read_text(encoding="utf-8"))
    cfg["paths"]["calib_dir"] = str(tmp_path / "calib")
    cfg["paths"]["scans_dir"] = str(tmp_path / "scans")
    cfg["paths"]["data_dir"] = str(tmp_path / "data")
    cfg["paths"]["sample_ply"] = str(tmp_path / "demo.ply")
    path = tmp_path / "config.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return path


def test_config_local_merges_without_exposing_tokens(tmp_path: Path, monkeypatch) -> None:
    path = _write_config(tmp_path)
    (tmp_path / "config.local.json").write_text(
        json.dumps(
            {
                "quiz": {
                    "public_url": "https://quiz.example.com/",
                    "operator_token": "local-operator",
                    "sync_token": "local-sync",
                }
            }
        ),
        encoding="utf-8",
    )

    cfg = load_config(path)
    assert cfg["quiz"]["public_url"] == "https://quiz.example.com/"
    assert cfg["quiz"]["operator_token"] == "local-operator"
    assert cfg["quiz"]["sync_token"] == "local-sync"

    monkeypatch.setenv("QUIZ_OPERATOR_TOKEN", "env-operator")
    monkeypatch.setenv("QUIZ_SYNC_TOKEN", "env-sync")
    settings = cloud_settings(cfg)
    assert settings["base_url"] == "https://quiz.example.com"
    assert settings["operator_token"] == "env-operator"
    assert settings["sync_token"] == "env-sync"

    safe = server.public_config(cfg)
    assert "operator_token" not in safe["quiz"]
    assert "sync_token" not in safe["quiz"]
    assert safe["quiz"]["public_url"] == "https://quiz.example.com/"


def test_cloud_client_sends_tokens_and_payloads() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/health"):
            return httpx.Response(200, json={"ok": True, "colombo_hour": "2026-12-15T09"})
        if request.url.path.endswith("/draw"):
            return httpx.Response(200, json={"state": "drawn", "winner_nickname": "Asha"})
        if request.url.path.endswith("/draw/redraw"):
            return httpx.Response(200, json={"state": "drawn", "winner_nickname": "Bimal"})
        if request.url.path.endswith("/claim/verify"):
            return httpx.Response(200, json={"valid": True, "nickname": "Asha"})
        if request.url.path.endswith("/claim/redeem"):
            return httpx.Response(200, json={"ok": True, "claim_id": "c1"})
        if request.url.path.endswith("/sync"):
            return httpx.Response(200, json={"draws": [], "claims": [], "redemptions": []})
        return httpx.Response(404, json={"error": "not found"})

    client = QuizCloudClient(
        "https://quiz.example.com/",
        "operator-token",
        "sync-token",
        transport=httpx.MockTransport(handler),
    )

    assert client.health()["ok"] is True
    assert seen[0].headers.get("authorization") is None

    assert client.draw("2026-12-15T09")["winner_nickname"] == "Asha"
    assert seen[1].headers["authorization"] == "Bearer operator-token"
    assert json.loads(seen[1].content) == {"hour": "2026-12-15T09"}

    client.redraw("2026-12-15T09", "winner did not claim")
    assert json.loads(seen[2].content) == {
        "hour": "2026-12-15T09",
        "reason": "winner did not claim",
    }

    client.verify_claim("ABCD-1234")
    assert json.loads(seen[3].content) == {"code": "ABCD-1234"}

    client.redeem_claim("ABCD-1234", "idem-1")
    assert json.loads(seen[4].content) == {
        "code": "ABCD-1234",
        "idempotency_key": "idem-1",
    }

    client.sync("2026-12-15T09:00:00.000Z")
    assert seen[5].headers["authorization"] == "Bearer sync-token"
    assert seen[5].url.params["since"] == "2026-12-15T09:00:00.000Z"


def test_cloud_client_maps_errors_and_missing_config() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={"error": "A draw already exists for this hour.", "draw": {"hour": "2026-12-15T09"}},
        )

    client = QuizCloudClient("https://quiz.example.com", "op", transport=httpx.MockTransport(handler))
    with pytest.raises(QuizCloudError) as exc:
        client.draw()
    assert exc.value.status == 409
    assert "already exists" in exc.value.message
    assert exc.value.body["draw"]["hour"] == "2026-12-15T09"

    with pytest.raises(QuizCloudError) as missing:
        QuizCloudClient("", "op").draw()
    assert missing.value.status == 503

    with pytest.raises(QuizCloudError) as no_token:
        QuizCloudClient("https://quiz.example.com", "").draw()
    assert no_token.value.status == 503


def test_client_from_config_uses_settings() -> None:
    cfg = {
        "quiz": {
            "public_url": "https://quiz.example.com/",
            "operator_token": "op",
            "sync_token": "sync",
        }
    }
    client = client_from_config(cfg)
    assert client.base_url == "https://quiz.example.com"
    assert client.operator_token == "op"
    assert client.sync_token == "sync"
