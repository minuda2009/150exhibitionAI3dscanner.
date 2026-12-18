"""Tests for the cloud quiz HTTP client and secret-safe config."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.server as server
from backend.quiz_cloud import QuizCloudClient, QuizCloudError, cloud_settings, client_from_config
from backend.quiz_sync import claim_fingerprint
from backend.quiz_time import colombo_hour_key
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
        if request.url.path.endswith("/leaderboard"):
            return httpx.Response(200, json={"hour": "2026-12-15T09", "rows": [{"nickname": "Asha"}]})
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

    client.leaderboard("2026-12-15T09")
    assert seen[5].headers.get("authorization") is None
    assert seen[5].url.params["hour"] == "2026-12-15T09"

    client.sync("2026-12-15T09:00:00.000Z")
    assert seen[6].headers["authorization"] == "Bearer sync-token"
    assert seen[6].url.params["since"] == "2026-12-15T09:00:00.000Z"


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


def _fake_app(tmp_path: Path, monkeypatch, fake_cloud) -> object:
    cfg = load_config(_write_config(tmp_path))

    class FakeHardware:
        def __init__(self, cfg):
            pass

        def configure_turntable(self, hspr):
            pass

    monkeypatch.setattr(server, "HardwareClient", FakeHardware)
    monkeypatch.setattr(server, "client_from_config", lambda cfg: fake_cloud)
    return server.create_app(cfg)


def test_draw_proxy_caches_only_public_fields(tmp_path: Path, monkeypatch) -> None:
    class FakeCloud:
        def draw(self, hour=None):
            return {
                "state": "drawn",
                "hour": "2026-12-15T09",
                "draw_id": "draw-secret",
                "claim_hash": "claim-secret",
                "claim_window_ends_at": "2026-12-15T10:10:00.000Z",
                "winner_nickname": "Asha",
                "winner_score": 8,
                "drawn_at": "2026-12-15T10:00:00.000Z",
                "status": "active",
                "entries": [
                    {
                        "entry_id": "entry-secret",
                        "device_id_hash": "device-secret",
                        "nickname": "Asha",
                        "score": 8,
                        "total": 8,
                        "submitted_at": "2026-12-15T09:58:00.000Z",
                    }
                ],
            }

    app = _fake_app(tmp_path, monkeypatch, FakeCloud())
    with TestClient(app) as client:
        response = client.post("/api/quiz/cloud/draw", json={})
        assert response.status_code == 200
        body = response.json()
        assert body["draw"]["winner_nickname"] == "Asha"
        assert "claim_hash" not in body["draw"]
        assert "entry_id" not in body["draw"]["entries"][0]

        latest = client.get("/api/quiz/cloud/draw/latest").json()
        assert latest["draw"]["winner_nickname"] == "Asha"

        with client.websocket_connect("/ws") as ws:
            snapshot = ws.receive_json()
        assert snapshot["quiz_draw"]["winner_nickname"] == "Asha"

    cache = json.loads((tmp_path / "data" / "quiz_cloud_cache.json").read_text())
    text = json.dumps(cache)
    assert "claim_hash" not in text
    assert "claim-secret" not in text
    assert "entry_id" not in text
    assert "device-secret" not in text
    assert cache["draw"]["entries"] == [
        {
            "nickname": "Asha",
            "score": 8,
            "total": 8,
            "submitted_at": "2026-12-15T09:58:00.000Z",
        }
    ]


def test_draw_proxy_caches_existing_draw_on_409(tmp_path: Path, monkeypatch) -> None:
    class FakeCloud:
        def draw(self, hour=None):
            raise QuizCloudError(
                "A draw already exists for this hour.",
                409,
                {"draw": {"hour": "2026-12-15T09", "winner_nickname": "Bimal", "claim_hash": "x"}},
            )

    app = _fake_app(tmp_path, monkeypatch, FakeCloud())
    with TestClient(app) as client:
        response = client.post("/api/quiz/cloud/draw", json={})
        assert response.status_code == 409
        assert response.json()["detail"] == "A draw already exists for this hour."
        latest = client.get("/api/quiz/cloud/draw/latest").json()
        assert latest["draw"]["winner_nickname"] == "Bimal"
        assert "claim_hash" not in latest["draw"]


def test_draw_proxy_rejects_open_or_invalid_hours(tmp_path: Path, monkeypatch) -> None:
    calls: list[str | None] = []

    class FakeCloud:
        def draw(self, hour=None):
            calls.append(hour)
            return {"state": "drawn", "hour": hour, "winner_nickname": "Asha"}

    app = _fake_app(tmp_path, monkeypatch, FakeCloud())
    now_hour = colombo_hour_key(datetime.now(timezone.utc))
    with TestClient(app) as client:
        assert client.post("/api/quiz/cloud/draw", json={"hour": now_hour}).status_code == 400
        assert client.post("/api/quiz/cloud/draw", json={"hour": "2099-01-01T00"}).status_code == 400
        assert client.post("/api/quiz/cloud/draw", json={"hour": "nope"}).status_code == 400
        assert calls == []

        ok = client.post("/api/quiz/cloud/draw", json={"hour": "2020-01-01T00"})
        assert ok.status_code == 200
        assert calls == ["2020-01-01T00"]


def test_claim_proxy_reuses_client_idempotency_key(tmp_path: Path, monkeypatch) -> None:
    seen: list[tuple[str, str]] = []

    class FakeCloud:
        def verify_claim(self, code):
            return {"valid": True, "nickname": "Asha", "code": code}

        def redeem_claim(self, code, idempotency_key, redeemed_at=None):
            seen.append((code, idempotency_key))
            return {"ok": True, "claim_id": "c1"}

    app = _fake_app(tmp_path, monkeypatch, FakeCloud())
    with TestClient(app) as client:
        assert client.post("/api/quiz/cloud/claim/verify", json={"code": " ABCD-1234 "}).json()[
            "nickname"
        ] == "Asha"
        assert (
            client.post(
                "/api/quiz/cloud/claim/redeem",
                json={"code": "ABCD-1234", "idempotency_key": "press-01"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/quiz/cloud/claim/redeem",
                json={"code": "ABCD-1234", "idempotency_key": "press-01"},
            ).status_code
            == 200
        )
        assert seen == [("ABCD-1234", "press-01"), ("ABCD-1234", "press-01")]
        assert (
            client.post(
                "/api/quiz/cloud/claim/redeem",
                json={"code": "ABCD-1234", "idempotency_key": "bad"},
            ).status_code
            == 400
        )


def test_replay_requires_cached_draw(tmp_path: Path, monkeypatch) -> None:
    class FakeCloud:
        pass

    app = _fake_app(tmp_path, monkeypatch, FakeCloud())
    with TestClient(app) as client:
        assert client.post("/api/quiz/cloud/draw/replay").status_code == 404


def test_redeem_marks_cached_draw_and_leaderboard_proxy(tmp_path: Path, monkeypatch) -> None:
    class FakeCloud:
        def draw(self, hour=None):
            return {
                "state": "drawn",
                "hour": "2026-12-15T09",
                "winner_nickname": "Asha",
                "winner_score": 8,
                "status": "active",
                "claim_window_ends_at": "2026-12-15T10:10:00.000Z",
                "entries": [{"nickname": "Asha", "score": 8, "total": 8}],
            }

        def leaderboard(self, hour=None):
            return {"hour": hour, "rows": [{"nickname": "Asha", "score": 8}]}

        def redeem_claim(self, code, idempotency_key, redeemed_at=None):
            return {
                "ok": True,
                "hour": "2026-12-15T09",
                "nickname": "Asha",
                "score": 8,
                "redeemed_at": "2026-12-15T10:05:00.000Z",
            }

    app = _fake_app(tmp_path, monkeypatch, FakeCloud())
    with TestClient(app) as client:
        assert client.post("/api/quiz/cloud/draw", json={}).status_code == 200
        board = client.get("/api/quiz/cloud/leaderboard?hour=2026-12-15T09").json()
        assert board["rows"][0]["nickname"] == "Asha"
        assert (
            client.post(
                "/api/quiz/cloud/claim/redeem",
                json={"code": "ABCD-1234", "idempotency_key": "press-01"},
            ).status_code
            == 200
        )
        latest = client.get("/api/quiz/cloud/draw/latest").json()
        assert latest["draw"]["claim_redeemed_at"] == "2026-12-15T10:05:00.000Z"


def test_verify_falls_back_to_cache_only_when_cloud_is_unreachable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("QUIZ_SYNC_TOKEN", "sync-" + "s" * 60)
    token = "sync-" + "s" * 60
    cfg_path = _write_config(tmp_path)
    cfg = load_config(cfg_path)
    cache_path = Path(cfg["paths"]["data_dir"]) / "quiz_sync_cache.json"
    cache = server.QuizSyncCache(cache_path, token)
    cache.apply(
        {
            "server_time": "2026-12-15T04:30:00.000Z",
            "next_since": "2026-12-15T04:30:00.000Z",
            "draws": [],
            "claims": [
                {
                    "claim_id": "c1",
                    "nickname": "Asha",
                    "score": 8,
                    "hour": "2026-12-15T09",
                    "issued_at": "2026-12-15T04:30:00.000Z",
                    "drawn_at": "2026-12-15T04:30:00.000Z",
                    "expires_at": "2026-12-15T04:40:00.000Z",
                    "redeemed_at": None,
                    "redeemed_by": None,
                    "revoked_at": None,
                    "claim_fingerprint": claim_fingerprint("ABCD-1234", token),
                }
            ],
            "redemptions": [],
        }
    )

    class OfflineCloud:
        def verify_claim(self, code):
            raise QuizCloudError("Cloud quiz is offline.", 0)

    app = _fake_app(tmp_path, monkeypatch, OfflineCloud())
    with TestClient(app) as client:
        response = client.post("/api/quiz/cloud/claim/verify", json={"code": "ABCD-1234"})
        assert response.status_code == 200
        body = response.json()
        assert body["offline"] is True
        assert body["valid"] is True
        assert body["decision"] == "OK to give the print slot (offline check)"
        assert "ABCD" not in response.text


def test_verify_trusts_cloud_when_it_answers(tmp_path: Path, monkeypatch) -> None:
    class OnlineCloud:
        def verify_claim(self, code):
            return {"valid": False, "reason": "not_found"}

    app = _fake_app(tmp_path, monkeypatch, OnlineCloud())
    with TestClient(app) as client:
        body = client.post("/api/quiz/cloud/claim/verify", json={"code": "ABCD-1234"}).json()
    assert body == {"valid": False, "reason": "not_found"}


def test_redeem_queues_when_cloud_offline_then_flushes_and_blocks_redraw(tmp_path: Path, monkeypatch) -> None:
    from datetime import datetime, timedelta, timezone

    token = "sync-" + "s" * 60
    monkeypatch.setenv("QUIZ_SYNC_TOKEN", token)
    config_path = _write_config(tmp_path)
    (tmp_path / "config.local.json").write_text(
        json.dumps({"quiz": {"public_url": "https://quiz.example.com", "sync_token": token}}),
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    expires = (now + timedelta(minutes=10)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    cache_path = Path(cfg["paths"]["data_dir"]) / "quiz_sync_cache.json"
    cache = server.QuizSyncCache(cache_path, token)
    cache.apply(
        {
            "server_time": now_iso,
            "next_since": now_iso,
            "draws": [],
            "claims": [
                {
                    "claim_id": "c1",
                    "nickname": "Asha",
                    "score": 8,
                    "hour": "2026-12-15T09",
                    "issued_at": now_iso,
                    "drawn_at": now_iso,
                    "expires_at": expires,
                    "redeemed_at": None,
                    "redeemed_by": None,
                    "revoked_at": None,
                    "claim_fingerprint": claim_fingerprint("ABCD-1234", token),
                }
            ],
            "redemptions": [],
        }
    )

    class FlakyCloud:
        offline = True
        calls = []

        def sync(self, since=None):
            return {"server_time": now_iso, "next_since": now_iso, "draws": [], "claims": [], "redemptions": []}

        def redeem_claim(self, code, key, redeemed_at=None):
            self.calls.append((code, key, redeemed_at))
            if self.offline:
                raise QuizCloudError("Cloud quiz is offline.", 0)
            return {"ok": True, "nickname": "Asha", "score": 8, "hour": "2026-12-15T09", "redeemed_at": now_iso}

    cloud = FlakyCloud()
    app = _fake_app(tmp_path, monkeypatch, cloud)
    with TestClient(app) as client:
        queued = client.post(
            "/api/quiz/cloud/claim/redeem",
            json={"code": "ABCD-1234", "idempotency_key": "queue-endpoint-1"},
        )
        assert queued.status_code == 202
        assert queued.json()["queued"] is True

        queue = client.get("/api/quiz/claim/queue").json()
        assert queue["pending_redeems"] == 1
        assert "ABCD" not in str(queue)

        redraw = client.post("/api/quiz/cloud/draw/redraw", json={"hour": "2026-12-15T09"})
        assert redraw.status_code == 409
        assert "queued" in redraw.json()["detail"]

        cloud.offline = False
        flushed = client.post("/api/quiz/claim/queue/flush")
        assert flushed.status_code == 200
        assert flushed.json()["pending_redeems"] == 0
        assert flushed.json()["items"][0]["status"] == "done"

    raw = (Path(cfg["paths"]["data_dir"]) / "quiz_redeem_queue.json").read_text(encoding="utf-8")
    assert "ABCD1234" not in raw
    assert "ABCD-1234" not in raw
    assert "****-1234" in raw
    assert cloud.calls[0][1] == "queue-endpoint-1"


def test_cloud_client_sends_offline_redeemed_at() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    client = QuizCloudClient(
        "https://quiz.example.com",
        "operator-token",
        transport=httpx.MockTransport(handler),
    )
    client.redeem_claim("ABCD-1234", "idem-1", redeemed_at="2026-12-15T04:35:00.000Z")
    assert json.loads(seen[0].content) == {
        "code": "ABCD-1234",
        "idempotency_key": "idem-1",
        "redeemed_at": "2026-12-15T04:35:00.000Z",
    }


def test_offline_sync_verify_queue_flush_then_redraw(tmp_path: Path, monkeypatch) -> None:
    token = "sync-" + "s" * 60
    monkeypatch.setenv("QUIZ_SYNC_TOKEN", token)
    config_path = _write_config(tmp_path)
    (tmp_path / "config.local.json").write_text(
        json.dumps({"quiz": {"public_url": "https://quiz.example.com", "sync_token": token}}),
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    expires = (now + timedelta(minutes=10)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    hour = colombo_hour_key(now - timedelta(hours=1))
    payload = {
        "server_time": now_iso,
        "next_since": now_iso,
        "draws": [],
        "claims": [
            {
                "claim_id": "c1",
                "nickname": "Asha",
                "score": 8,
                "hour": hour,
                "issued_at": now_iso,
                "drawn_at": now_iso,
                "expires_at": expires,
                "redeemed_at": None,
                "redeemed_by": None,
                "revoked_at": None,
                "claim_fingerprint": claim_fingerprint("ABCD-1234", token),
            }
        ],
        "redemptions": [],
    }

    class Cloud:
        offline = True
        redeemed_at = None

        def sync(self, since=None):
            return payload

        def verify_claim(self, code):
            raise QuizCloudError("Cloud quiz is offline.", 0)

        def redeem_claim(self, code, key, redeemed_at=None):
            if self.offline:
                raise QuizCloudError("Cloud quiz is offline.", 0)
            self.redeemed_at = now_iso
            return {"ok": True, "nickname": "Asha", "score": 8, "hour": hour, "redeemed_at": now_iso}

        def redraw(self, hour, reason=None):
            return {
                "state": "drawn",
                "hour": hour,
                "mode": "full_marks",
                "entries_count": 1,
                "winner_nickname": "Bimal",
                "winner_score": 8,
                "drawn_at": now_iso,
                "claim_window_ends_at": expires,
                "status": "active",
                "entries": [{"nickname": "Bimal", "score": 8, "total": 8}],
            }

    cloud = Cloud()
    app = _fake_app(tmp_path, monkeypatch, cloud)
    with TestClient(app) as client:
        client.post("/api/quiz/sync/refresh")
        verify = client.post("/api/quiz/cloud/claim/verify", json={"code": "ABCD-1234"})
        assert verify.status_code == 200
        assert verify.json()["offline"] is True
        assert verify.json()["valid"] is True

        redeem = client.post(
            "/api/quiz/cloud/claim/redeem",
            json={"code": "ABCD-1234", "idempotency_key": "offline-flow-1"},
        )
        assert redeem.status_code == 202
        assert client.post("/api/quiz/cloud/draw/redraw", json={"hour": hour}).status_code == 409

        cloud.offline = False
        flushed = client.post("/api/quiz/claim/queue/flush")
        assert flushed.status_code == 200
        assert flushed.json()["pending_redeems"] == 0
        assert flushed.json()["items"][0]["status"] == "done"

        redraw = client.post("/api/quiz/cloud/draw/redraw", json={"hour": hour})
        assert redraw.status_code == 200
        assert redraw.json()["draw"]["winner_nickname"] == "Bimal"


def test_redraw_blocked_for_pending_redeem_and_allowed_after_done_or_dismissed(tmp_path: Path, monkeypatch) -> None:
    token = "sync-" + "s" * 60
    monkeypatch.setenv("QUIZ_SYNC_TOKEN", token)
    config_path = _write_config(tmp_path)
    (tmp_path / "config.local.json").write_text(
        json.dumps({"quiz": {"public_url": "https://quiz.example.com", "sync_token": token}}),
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    expires = (now + timedelta(minutes=10)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    hour = colombo_hour_key(now - timedelta(hours=1))
    cache = server.QuizSyncCache(Path(cfg["paths"]["data_dir"]) / "quiz_sync_cache.json", token)
    cache.apply(
        {
            "server_time": now_iso,
            "next_since": now_iso,
            "draws": [],
            "claims": [
                {
                    "claim_id": f"claim-{code}",
                    "nickname": "Asha",
                    "score": 8,
                    "hour": hour,
                    "issued_at": now_iso,
                    "drawn_at": now_iso,
                    "expires_at": expires,
                    "redeemed_at": None,
                    "redeemed_by": None,
                    "revoked_at": None,
                    "claim_fingerprint": claim_fingerprint(code, token),
                }
                for code in ("ABCD-1234", "WXYZ-9876")
            ],
            "redemptions": [],
        },
        received_at_ms=now.timestamp() * 1000,
    )

    class QueueCloud:
        offline = True
        reject = False

        def sync(self, since=None):
            return {"server_time": now_iso, "next_since": now_iso, "draws": [], "claims": [], "redemptions": []}

        def redeem_claim(self, code, key, redeemed_at=None):
            if self.offline:
                raise QuizCloudError("Cloud quiz is offline.", 0)
            if self.reject:
                raise QuizCloudError("The claim window ended.", 409, {"reason": "expired"})
            return {"ok": True, "nickname": "Asha", "score": 8, "hour": hour, "redeemed_at": now_iso}

        def redraw(self, hour, reason=None):
            return {
                "state": "drawn",
                "hour": hour,
                "mode": "full_marks",
                "entries_count": 1,
                "winner_nickname": "Bimal",
                "winner_score": 8,
                "drawn_at": now_iso,
                "claim_window_ends_at": expires,
                "status": "active",
                "entries": [{"nickname": "Bimal", "score": 8, "total": 8}],
            }

    cloud = QueueCloud()
    app = _fake_app(tmp_path, monkeypatch, cloud)
    refusal = "A redeem for this hour is queued. Send it before redrawing."
    with TestClient(app) as client:
        queued = client.post(
            "/api/quiz/cloud/claim/redeem",
            json={"code": "ABCD-1234", "idempotency_key": "redraw-done-key"},
        )
        assert queued.status_code == 202
        blocked = client.post("/api/quiz/cloud/draw/redraw", json={"hour": hour})
        assert blocked.status_code == 409
        assert blocked.json()["detail"] == refusal

        cloud.offline = False
        done = client.post("/api/quiz/claim/queue/flush")
        assert done.status_code == 200
        assert done.json()["items"][0]["status"] == "done"
        assert client.post("/api/quiz/cloud/draw/redraw", json={"hour": hour}).status_code == 200

        cloud.offline = True
        queued = client.post(
            "/api/quiz/cloud/claim/redeem",
            json={"code": "WXYZ-9876", "idempotency_key": "redraw-dismiss-key"},
        )
        assert queued.status_code == 202
        blocked = client.post("/api/quiz/cloud/draw/redraw", json={"hour": hour})
        assert blocked.status_code == 409
        assert blocked.json()["detail"] == refusal

        cloud.offline = False
        cloud.reject = True
        rejected = client.post("/api/quiz/claim/queue/flush")
        assert rejected.status_code == 200
        item = next(row for row in rejected.json()["items"] if row["status"] == "rejected")
        dismissed = client.post(f"/api/quiz/claim/queue/{item['queue_id']}/dismiss")
        assert dismissed.status_code == 200
        assert client.post("/api/quiz/cloud/draw/redraw", json={"hour": hour}).status_code == 200
