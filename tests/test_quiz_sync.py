"""Tests for the laptop-side cloud quiz cache."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.quiz_cloud import QuizCloudError
from backend.quiz_sync import (
    QuizSyncCache,
    QuizSyncService,
    RedeemQueue,
    RedeemQueueConflict,
    claim_fingerprint,
    normalize_claim_code,
)

TOKEN = "s" * 64
CODE = "ABCD-1234"
SERVER_TIME = "2026-12-15T04:30:00.000Z"


def _ms(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000


def _payload(**overrides):
    payload = {
        "server_time": SERVER_TIME,
        "next_since": SERVER_TIME,
        "draws": [
            {
                "hour": "2026-12-15T09",
                "mode": "full_marks",
                "entries_count": 1,
                "winner_nickname": "Asha",
                "winner_score": 8,
                "winner_submitted_at": None,
                "drawn_at": "2026-12-15T04:30:00.000Z",
                "claim_window_ends_at": "2026-12-15T04:40:00.000Z",
                "claim_redeemed_at": None,
                "status": "active",
                "redrawn_at": None,
                "entries": [{"nickname": "Asha", "score": 8, "total": 8, "submitted_at": None}],
            }
        ],
        "claims": [
            {
                "claim_id": "claim-1",
                "entry_id": "entry-secret",
                "draw_id": "draw-secret",
                "hour": "2026-12-15T09",
                "nickname": "Asha",
                "score": 8,
                "code_hash": "claim-hash-secret",
                "issued_at": "2026-12-15T04:30:00.000Z",
                "drawn_at": "2026-12-15T04:30:00.000Z",
                "expires_at": "2026-12-15T04:40:00.000Z",
                "redeemed_at": None,
                "redeemed_by": None,
                "revoked_at": None,
                "idempotency_key": "idem-secret",
                "claim_fingerprint": claim_fingerprint(CODE, TOKEN),
            }
        ],
        "redemptions": [],
    }
    payload.update(overrides)
    return payload


def test_shared_normalisation_vectors_match_cloud() -> None:
    vectors = json.loads(
        (Path(__file__).parent / "fixtures" / "claim_normalisation.json").read_text(encoding="utf-8")
    )
    for vector in vectors:
        assert normalize_claim_code(vector["input"]) == vector["normalized"]


def test_cache_never_stores_codes_hashes_or_tokens(tmp_path: Path) -> None:
    cache = QuizSyncCache(tmp_path / "quiz_sync_cache.json", TOKEN, now=lambda: _ms(SERVER_TIME) / 1000)
    cache.apply(_payload(), received_at_ms=_ms(SERVER_TIME))

    raw = (tmp_path / "quiz_sync_cache.json").read_text(encoding="utf-8")
    assert "ABCD1234" not in raw
    assert CODE not in raw
    assert "claim-hash-secret" not in raw
    assert "idem-secret" not in raw
    assert "entry-secret" not in raw
    assert "draw-secret" not in raw
    assert "operator_token" not in raw
    assert "sync_token" not in raw
    assert claim_fingerprint(CODE, TOKEN) in raw

    reloaded = QuizSyncCache(tmp_path / "quiz_sync_cache.json", TOKEN)
    result = reloaded.verify(CODE, now_ms=_ms("2026-12-15T04:35:00.000Z"))
    assert result["valid"] is True
    assert result["offline"] is True
    assert result["decision"] == "OK to give the print slot (offline check)"


def test_cache_uses_server_clock_offset_and_warns(tmp_path: Path) -> None:
    local_ms = _ms("2026-12-15T04:27:00.000Z")
    cache = QuizSyncCache(
        tmp_path / "quiz_sync_cache.json",
        TOKEN,
        now=lambda: _ms("2026-12-15T04:29:00.000Z") / 1000,
    )
    cache.apply(_payload(), received_at_ms=local_ms)

    assert cache.clock_offset_ms == 180_000
    assert cache.cache_age_seconds() == 120
    status = cache.status()
    assert status["clock_offset_seconds"] == 180.0
    assert status["clock_skew_warning"] is True


def test_not_in_cache_yet_uses_latest_closed_hour_plus_five_minutes(tmp_path: Path) -> None:
    stale = QuizSyncCache(
        tmp_path / "stale.json",
        TOKEN,
        now=lambda: _ms("2026-12-15T04:10:00.000Z") / 1000,
    )
    stale.apply(_payload(), received_at_ms=_ms(SERVER_TIME))
    # Colombo 10:10, latest closed hour ended at 10:00; cache is from 10:00.
    assert stale.verify("ABCD-9999", now_ms=_ms("2026-12-15T04:40:00.000Z"))["reason"] == "not_in_cache_yet"

    fresh = QuizSyncCache(
        tmp_path / "fresh.json",
        TOKEN,
        now=lambda: _ms("2026-12-15T04:40:00.000Z") / 1000,
    )
    fresh.apply(_payload(server_time="2026-12-15T04:36:00.000Z"), received_at_ms=_ms("2026-12-15T04:36:00.000Z"))
    assert fresh.verify("ABCD-9999", now_ms=_ms("2026-12-15T04:40:00.000Z"))["reason"] == "not_found"


def test_missing_code_after_stale_sync_is_not_in_cache_yet(tmp_path: Path) -> None:
    cache = QuizSyncCache(tmp_path / "stale.json", TOKEN, now=lambda: _ms(SERVER_TIME) / 1000)
    cache.apply(_payload(), received_at_ms=_ms(SERVER_TIME))
    result = cache.verify("ABCD-9999", now_ms=_ms("2026-12-15T04:40:00.000Z"))
    assert result["valid"] is False
    assert result["reason"] == "not_in_cache_yet"
    assert result["decision"] == "Do not give the print slot yet"


def test_missing_code_after_fresh_sync_is_not_found(tmp_path: Path) -> None:
    cache = QuizSyncCache(
        tmp_path / "fresh.json",
        TOKEN,
        now=lambda: _ms("2026-12-15T04:40:00.000Z") / 1000,
    )
    cache.apply(_payload(server_time="2026-12-15T04:36:00.000Z"), received_at_ms=_ms("2026-12-15T04:36:00.000Z"))
    result = cache.verify("ABCD-9999", now_ms=_ms("2026-12-15T04:40:00.000Z"))
    assert result["valid"] is False
    assert result["reason"] == "not_found"
    assert result["decision"] == "Do not give the print slot yet"


class FakeSyncClient:
    def __init__(self, payload=None, error=None):
        self.payload = payload or _payload()
        self.error = error
        self.calls = []

    def sync(self, since=None):
        self.calls.append(since)
        if self.error:
            raise self.error
        return self.payload


def test_sync_service_refreshes_and_advances_since(tmp_path: Path) -> None:
    cfg = {"quiz": {"public_url": "https://quiz.example.com", "sync_token": TOKEN}}
    cache = QuizSyncCache(tmp_path / "cache.json", TOKEN, now=lambda: _ms(SERVER_TIME) / 1000)
    fake = FakeSyncClient()
    service = QuizSyncService(cfg, cache, client_factory=lambda _cfg: fake, now=lambda: _ms(SERVER_TIME) / 1000)

    assert service.configured is True
    first = service.refresh_once()
    assert first["online"] is True
    assert fake.calls == [None]
    assert cache.next_since == SERVER_TIME

    service.refresh_once()
    assert fake.calls == [None, SERVER_TIME]


def test_sync_failure_keeps_cache_and_records_error(tmp_path: Path) -> None:
    cfg = {"quiz": {"public_url": "https://quiz.example.com", "sync_token": TOKEN}}
    cache = QuizSyncCache(tmp_path / "cache.json", TOKEN, now=lambda: _ms(SERVER_TIME) / 1000)
    cache.apply(_payload(), received_at_ms=_ms(SERVER_TIME))
    fake = FakeSyncClient(error=QuizCloudError("Cloud quiz is offline.", 0))
    service = QuizSyncService(cfg, cache, client_factory=lambda _cfg: fake, now=lambda: _ms(SERVER_TIME) / 1000)

    status = service.refresh_once()
    assert status["online"] is False
    assert "offline" in status["last_error"]
    assert cache.verify(CODE, now_ms=_ms("2026-12-15T04:35:00.000Z"))["valid"] is True


def test_offline_verify_decision_states(tmp_path: Path) -> None:
    cache = QuizSyncCache(tmp_path / "cache.json", TOKEN, now=lambda: _ms(SERVER_TIME) / 1000)
    cache.apply(_payload(), received_at_ms=_ms(SERVER_TIME))
    valid = cache.verify(CODE, now_ms=_ms("2026-12-15T04:35:00.000Z"))
    assert valid["decision"] == "OK to give the print slot (offline check)"

    redeemed = QuizSyncCache(tmp_path / "redeemed.json", TOKEN)
    redeemed.apply(
        _payload(
            claims=[
                {
                    **_payload()["claims"][0],
                    "redeemed_at": "2026-12-15T04:35:00.000Z",
                    "redeemed_by": "operator",
                }
            ]
        )
    )
    result = redeemed.verify(CODE, now_ms=_ms("2026-12-15T04:36:00.000Z"))
    assert result["redeemed"] is True
    assert result["decision"] == "Do not give the print slot yet"

    expired = cache.verify(CODE, now_ms=_ms("2026-12-15T04:41:00.000Z"))
    assert expired["expired"] is True
    assert expired["decision"] == "Do not give the print slot yet"

    revoked = QuizSyncCache(tmp_path / "revoked.json", TOKEN)
    revoked.apply(
        _payload(
            claims=[
                {
                    **_payload()["claims"][0],
                    "revoked_at": "2026-12-15T04:35:00.000Z",
                }
            ],
            draws=[{**_payload()["draws"][0], "status": "redrawn", "redrawn_at": "2026-12-15T04:35:00.000Z"}],
        )
    )
    result = revoked.verify(CODE, now_ms=_ms("2026-12-15T04:36:00.000Z"))
    assert result["reason"] == "redrawn"
    assert result["decision"] == "Do not give the print slot yet"


def _queue(tmp_path: Path) -> RedeemQueue:
    return RedeemQueue(
        tmp_path / "quiz_redeem_queue.json",
        TOKEN,
        now=lambda: _ms("2026-12-15T04:35:00.000Z") / 1000,
    )


class FakeRedeemClient:
    def __init__(self, result=None, error=None):
        self.result = result or {
            "ok": True,
            "nickname": "Asha",
            "score": 8,
            "hour": "2026-12-15T09",
            "redeemed_at": "2026-12-15T04:35:00.000Z",
        }
        self.error = error
        self.calls = []

    def redeem_claim(self, code, key, redeemed_at=None):
        self.calls.append((code, key, redeemed_at))
        if self.error:
            raise self.error
        return self.result


def test_queue_dedupes_same_code_and_key(tmp_path: Path) -> None:
    queue = _queue(tmp_path)
    first = queue.enqueue(CODE, "queue-key-1", "2026-12-15T04:35:00.000Z", hour="2026-12-15T09")
    again = queue.enqueue(CODE, "queue-key-1", "2026-12-15T04:35:00.000Z", hour="2026-12-15T09")
    assert first["queue_id"] == again["queue_id"]
    with pytest.raises(RedeemQueueConflict):
        queue.enqueue(CODE, "queue-key-2", "2026-12-15T04:35:00.000Z", hour="2026-12-15T09")


def test_queue_done_and_dismissed_keep_only_masked_code(tmp_path: Path) -> None:
    queue = _queue(tmp_path)
    item = queue.enqueue(CODE, "queue-key-1", "2026-12-15T04:35:00.000Z", hour="2026-12-15T09")
    queue.flush(FakeRedeemClient())
    raw = (tmp_path / "quiz_redeem_queue.json").read_text(encoding="utf-8")
    assert "ABCD1234" not in raw
    assert CODE not in raw
    assert "****-1234" in raw

    rejected = queue.enqueue("WXYZ-9876", "queue-key-2", "2026-12-15T04:35:00.000Z", hour="2026-12-15T09")
    queue.mark_rejected(rejected["queue_id"], "Claim code not found.")
    queue.dismiss(rejected["queue_id"])
    raw = (tmp_path / "quiz_redeem_queue.json").read_text(encoding="utf-8")
    assert "WXYZ9876" not in raw
    assert "WXYZ-9876" not in raw
    assert "****-9876" in raw


def test_flush_retries_with_same_key_and_redeemed_at(tmp_path: Path) -> None:
    queue = _queue(tmp_path)
    item = queue.enqueue(CODE, "queue-key-1", "2026-12-15T04:35:00.000Z", hour="2026-12-15T09")
    fake = FakeRedeemClient()
    queue.flush(fake)
    assert fake.calls == [("ABCD1234", "queue-key-1", "2026-12-15T04:35:00.000Z")]
    assert queue.public_items()[0]["status"] == "done"
    assert queue.public_items()[0]["queue_id"] == item["queue_id"]


def test_flush_409_already_redeemed_with_same_key_counts_as_done(tmp_path: Path) -> None:
    queue = _queue(tmp_path)
    queue.enqueue(CODE, "queue-key-1", "2026-12-15T04:35:00.000Z", hour="2026-12-15T09")
    fake = FakeRedeemClient(
        error=QuizCloudError(
            "Claim code cannot be redeemed.",
            409,
            {
                "reason": "already_redeemed",
                "same_idempotency_key": True,
                "claim": {"nickname": "Asha", "hour": "2026-12-15T09", "redeemed_at": "2026-12-15T04:35:00.000Z"},
            },
        )
    )
    queue.flush(fake)
    assert queue.public_items()[0]["status"] == "done"
    assert queue.summary()["rejected_redeems"] == 0


def test_flush_409_already_redeemed_with_other_key_is_rejected(tmp_path: Path) -> None:
    queue = _queue(tmp_path)
    queue.enqueue(CODE, "queue-key-1", "2026-12-15T04:35:00.000Z", hour="2026-12-15T09")
    fake = FakeRedeemClient(
        error=QuizCloudError(
            "Claim code cannot be redeemed.",
            409,
            {"reason": "already_redeemed", "same_idempotency_key": False},
        )
    )
    queue.flush(fake)
    item = queue.public_items()[0]
    assert item["status"] == "rejected"
    assert item["last_error"] == "Claim code cannot be redeemed."
    assert queue.summary()["rejected_redeems"] == 1
