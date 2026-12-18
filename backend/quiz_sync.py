"""Offline cache for the cloud quiz draw and claim status.

What it does: mirrors draws and claim status from the cloud into a local JSON
file, and provides the clock offset used by offline checks. How to run: start
the backend normally; this module is used by backend/server.py.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from backend.quiz_cloud import QuizCloudError, client_from_config, cloud_settings, public_draw
from backend.quiz_time import COLOMBO

CROCKFORD_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CLAIM_FIELDS = (
    "claim_id",
    "nickname",
    "score",
    "hour",
    "issued_at",
    "drawn_at",
    "expires_at",
    "redeemed_at",
    "redeemed_by",
    "revoked_at",
    "claim_fingerprint",
)
CLOCK_WARNING_MS = 2 * 60 * 1000


def normalize_claim_code(value: Any) -> str:
    text = re.sub(r"[^0-9A-Z]", "", str(value or "").upper())
    return text.replace("I", "1").replace("L", "1").replace("O", "0")


def mask_claim_code(value: Any) -> str:
    normalized = normalize_claim_code(value)
    return f"****-{normalized[-4:]}" if len(normalized) >= 4 else "****"


def claim_fingerprint(value: Any, sync_token: str) -> str:
    if not sync_token:
        return ""
    message = f"claim:{normalize_claim_code(value)}".encode("utf-8")
    return hmac.new(sync_token.encode("utf-8"), message, hashlib.sha256).hexdigest()


def fingerprint_key_id(sync_token: str) -> str:
    if not sync_token:
        return ""
    return hashlib.sha256(sync_token.encode("utf-8")).hexdigest()[:12]


def parse_iso(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso_from_ms(value: float) -> str:
    return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _safe_claim(claim: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(claim, dict) or not claim.get("claim_fingerprint"):
        return None
    return {key: claim.get(key) for key in CLAIM_FIELDS}


def _safe_draw(draw: Any) -> Optional[Dict[str, Any]]:
    return public_draw(draw)


class QuizSyncCache:
    """Thread-safe local snapshot of cloud draws and claims."""

    def __init__(
        self,
        path: Path,
        sync_token: str = "",
        now: Callable[[], float] = time.time,
    ):
        self.path = Path(path)
        self.sync_token = str(sync_token or "")
        self._now = now
        self._lock = threading.RLock()
        self._state = self._empty()
        self._load()

    def _empty(self) -> Dict[str, Any]:
        return {
            "server_time": None,
            "synced_at": None,
            "next_since": None,
            "clock_offset_ms": 0,
            "fingerprint_key_id": fingerprint_key_id(self.sync_token),
            "draws": {},
            "claims": {},
            "redemptions": {},
        }

    @property
    def next_since(self) -> Optional[str]:
        with self._lock:
            return self._state.get("next_since")

    @property
    def clock_offset_ms(self) -> int:
        with self._lock:
            return int(self._state.get("clock_offset_ms") or 0)

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        state = self._empty()
        for key in ("server_time", "synced_at", "next_since", "clock_offset_ms"):
            if key in raw:
                state[key] = raw[key]
        expected_key = fingerprint_key_id(self.sync_token)
        if raw.get("fingerprint_key_id") == expected_key:
            for key in ("draws", "claims", "redemptions"):
                if isinstance(raw.get(key), dict):
                    state[key] = raw[key]
        self._state = state

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(self._state)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def apply(self, payload: Dict[str, Any], received_at_ms: Optional[float] = None) -> None:
        if not isinstance(payload, dict):
            return
        with self._lock:
            server_time = payload.get("server_time")
            server_dt = parse_iso(server_time)
            local_ms = float(received_at_ms if received_at_ms is not None else self._now() * 1000)
            if server_dt is not None:
                self._state["server_time"] = server_time
                self._state["synced_at"] = server_time
                self._state["clock_offset_ms"] = int(server_dt.timestamp() * 1000 - local_ms)
            next_since = payload.get("next_since") or server_time
            if next_since:
                self._state["next_since"] = next_since

            for draw in payload.get("draws") or []:
                safe = _safe_draw(draw)
                if safe and safe.get("hour"):
                    self._state["draws"][safe["hour"]] = safe
            for claim in payload.get("claims") or []:
                safe = _safe_claim(claim)
                if safe:
                    key = safe.get("claim_id") or safe["claim_fingerprint"]
                    self._state["claims"][key] = safe
            for claim in payload.get("redemptions") or []:
                safe = _safe_claim(claim)
                if safe:
                    key = safe.get("claim_id") or safe["claim_fingerprint"]
                    self._state["redemptions"][key] = safe
                    self._state["claims"][key] = safe
            self._save()

    def corrected_now_ms(self) -> int:
        with self._lock:
            return int(self._now() * 1000 + int(self._state.get("clock_offset_ms") or 0))

    def corrected_now(self) -> datetime:
        return datetime.fromtimestamp(self.corrected_now_ms() / 1000.0, tz=timezone.utc)

    def corrected_now_iso(self) -> str:
        return iso_from_ms(self.corrected_now_ms())

    def cache_age_seconds(self) -> Optional[int]:
        with self._lock:
            synced = parse_iso(self._state.get("synced_at"))
        if synced is None:
            return None
        return max(0, int((self.corrected_now_ms() - synced.timestamp() * 1000) / 1000))

    def _claim_for_code(self, code: Any) -> Optional[Dict[str, Any]]:
        fingerprint = claim_fingerprint(code, self.sync_token)
        if not fingerprint:
            return None
        for claim in self._state["claims"].values():
            if claim.get("claim_fingerprint") == fingerprint:
                return dict(claim)
        return None

    def _not_in_cache_yet(self, now_ms: int) -> bool:
        synced = parse_iso(self._state.get("synced_at"))
        if synced is None:
            return True
        local = datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc).astimezone(COLOMBO)
        latest_closed_hour_end = local.replace(minute=0, second=0, microsecond=0)
        return synced < latest_closed_hour_end + timedelta(minutes=5)

    def verify(self, code: Any, now_ms: Optional[int] = None) -> Dict[str, Any]:
        with self._lock:
            now_ms = int(now_ms if now_ms is not None else self.corrected_now_ms())
            base = {
                "offline": True,
                "cache_age_seconds": self.cache_age_seconds(),
                "cache_synced_at": self._state.get("synced_at"),
            }
            normalized = normalize_claim_code(code)
            if len(normalized) != 8 or any(ch not in CROCKFORD_ALPHABET for ch in normalized):
                return {**base, "valid": False, "reason": "not_found", "decision": "Do not give the print slot yet."}
            claim = self._claim_for_code(normalized)
            if claim is None:
                reason = "not_in_cache_yet" if self._not_in_cache_yet(now_ms) else "not_found"
                return {**base, "valid": False, "reason": reason, "decision": "Do not give the print slot yet."}

            result = {
                **base,
                "valid": True,
                "nickname": claim.get("nickname"),
                "score": claim.get("score"),
                "hour": claim.get("hour"),
                "claim_id": claim.get("claim_id"),
                "redeemed": bool(claim.get("redeemed_at")),
                "redeemed_at": claim.get("redeemed_at"),
                "expires_at": claim.get("expires_at"),
                "revoked_at": claim.get("revoked_at"),
                "expired": False,
                "decision": "OK to give the print slot (offline check)",
            }
            if claim.get("revoked_at"):
                draw = self._state["draws"].get(claim.get("hour")) or {}
                result.update(
                    {
                        "valid": False,
                        "reason": "redrawn" if draw.get("status") == "redrawn" or draw.get("redrawn_at") else "revoked",
                        "decision": "Do not give the print slot yet.",
                    }
                )
                return result
            if claim.get("redeemed_at"):
                result["decision"] = "Do not give the print slot yet."
                return result
            expires = parse_iso(claim.get("expires_at"))
            if expires is not None and now_ms >= int(expires.timestamp() * 1000):
                result.update(
                    {
                        "valid": False,
                        "expired": True,
                        "reason": "expired",
                        "decision": "Do not give the print slot yet.",
                    }
                )
            return result

    def mark_redeemed(self, code: Any, redeemed_at: str) -> None:
        with self._lock:
            fingerprint = claim_fingerprint(code, self.sync_token)
            for key, claim in list(self._state["claims"].items()):
                if claim.get("claim_fingerprint") == fingerprint:
                    self._state["claims"][key] = {**claim, "redeemed_at": redeemed_at}
            self._save()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            offset_ms = int(self._state.get("clock_offset_ms") or 0)
            return {
                "configured": bool(self.sync_token),
                "synced_at": self._state.get("synced_at"),
                "cache_age_seconds": self.cache_age_seconds(),
                "clock_offset_seconds": round(offset_ms / 1000.0, 1),
                "clock_skew_warning": abs(offset_ms) > CLOCK_WARNING_MS,
                "draws": len(self._state["draws"]),
                "claims": len(self._state["claims"]),
                "pending_redeems": 0,
                "rejected_redeems": 0,
            }


class QuizSyncService:
    """Refresh the local cache about every 30 seconds without blocking FastAPI."""

    def __init__(
        self,
        cfg: Dict[str, Any],
        cache: QuizSyncCache,
        *,
        queue: Optional["RedeemQueue"] = None,
        client_factory: Callable[[Dict[str, Any]], Any] = client_from_config,
        interval_s: Optional[float] = None,
        now: Callable[[], float] = time.time,
    ):
        settings = cloud_settings(cfg)
        self.cfg = cfg
        self.cache = cache
        self.queue = queue
        self.configured = bool(settings["base_url"] and settings["sync_token"])
        self.interval_s = max(10.0, float(interval_s if interval_s is not None else cfg.get("quiz", {}).get("sync_interval_seconds", 30)))
        self._client_factory = client_factory
        self._now = now
        self._stop = threading.Event()
        self._refresh_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self.online = False
        self.last_error = ""

    def status(self) -> Dict[str, Any]:
        data = self.cache.status()
        if self.queue is not None:
            data.update(self.queue.summary())
        data.update({"configured": self.configured, "online": self.online, "last_error": self.last_error})
        return data

    def refresh_once(self) -> Dict[str, Any]:
        if not self.configured:
            self.online = False
            self.last_error = "Cloud quiz sync is not configured."
            return self.status()
        with self._refresh_lock:
            try:
                client = self._client_factory(self.cfg)
                payload = client.sync(self.cache.next_since)
                self.cache.apply(payload)
                if self.queue is not None:
                    self.queue.flush(client, self.cache)
                self.online = True
                self.last_error = ""
            except QuizCloudError as exc:
                self.online = False
                self.last_error = exc.message
            except Exception as exc:
                self.online = False
                self.last_error = f"Cloud quiz sync failed: {exc}"
            return self.status()

    def flush_queue(self) -> Dict[str, Any]:
        if not self.configured:
            return self.status()
        with self._refresh_lock:
            try:
                client = self._client_factory(self.cfg)
                flush_error = ""
                if self.queue is not None:
                    flush_error = str(self.queue.flush(client, self.cache).get("last_error") or "")
                self.online = not flush_error
                self.last_error = flush_error
            except QuizCloudError as exc:
                self.online = False
                self.last_error = exc.message
            except Exception as exc:
                self.online = False
                self.last_error = f"Cloud redeem failed: {exc}"
            return self.status()

    def start(self) -> None:
        if not self.configured or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="quiz-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=3)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.refresh_once()
            self._stop.wait(self.interval_s)


class RedeemQueueConflict(Exception):
    """A queued redeem cannot be added without risking a double redeem."""


class RedeemQueue:
    """Persist offline redeems until the cloud confirms them.

    The raw code is kept only while an entry is pending. Done, rejected and
    dismissed entries keep only the masked code.
    """

    TERMINAL = ("done", "rejected", "dismissed")

    def __init__(self, path: Path, sync_token: str = "", now: Callable[[], float] = time.time):
        self.path = Path(path)
        self.sync_token = str(sync_token or "")
        self._now = now
        self._lock = threading.RLock()
        self._flush_lock = threading.Lock()
        self._items: list[Dict[str, Any]] = self._load()
        self.last_error = ""

    def _load(self) -> list[Dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = raw.get("items") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return []
        cleaned = []
        for item in items:
            if not isinstance(item, dict) or not item.get("queue_id"):
                continue
            item = dict(item)
            if item.get("status") in self.TERMINAL:
                item.pop("code", None)
            cleaned.append(item)
        return cleaned

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        items = []
        for item in self._items:
            copy = dict(item)
            if copy.get("status") in self.TERMINAL:
                copy.pop("code", None)
            items.append(copy)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps({"items": items}, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def _find_by_code(self, code: Any) -> Optional[Dict[str, Any]]:
        fingerprint = claim_fingerprint(code, self.sync_token)
        if not fingerprint:
            return None
        for item in self._items:
            if item.get("code_key") == fingerprint:
                return item
        return None

    def find_pending(self, code: Any) -> Optional[Dict[str, Any]]:
        with self._lock:
            item = self._find_by_code(code)
            if item and item.get("status") in ("pending", "sending"):
                return dict(item)
            return None

    def has_pending_hour(self, hour: str) -> bool:
        with self._lock:
            return any(
                item.get("status") in ("pending", "sending") and item.get("hour") == hour
                for item in self._items
            )

    def enqueue(
        self,
        code: Any,
        idempotency_key: str,
        redeemed_at: str,
        *,
        hour: Optional[str] = None,
    ) -> Dict[str, Any]:
        normalized = normalize_claim_code(code)
        fingerprint = claim_fingerprint(normalized, self.sync_token)
        if not fingerprint:
            raise RedeemQueueConflict("Cloud sync is not configured, so the redeem cannot be queued.")
        with self._lock:
            existing = self._find_by_code(normalized)
            if existing:
                if existing.get("status") in ("pending", "sending") and existing.get("idempotency_key") == idempotency_key:
                    return dict(existing)
                raise RedeemQueueConflict("This claim code is already queued.")
            item = {
                "queue_id": uuid.uuid4().hex,
                "code_key": fingerprint,
                "code": normalized,
                "code_masked": mask_claim_code(normalized),
                "idempotency_key": idempotency_key,
                "created_at": iso_from_ms(self._now() * 1000),
                "redeemed_at": redeemed_at,
                "hour": hour,
                "status": "pending",
                "attempts": 0,
                "last_error": "",
                "nickname": None,
            }
            self._items.append(item)
            self._save()
            return dict(item)

    def public_items(self) -> list[Dict[str, Any]]:
        with self._lock:
            return [
                {
                    "queue_id": item.get("queue_id"),
                    "code_masked": item.get("code_masked") or mask_claim_code(item.get("code", "")),
                    "status": item.get("status"),
                    "created_at": item.get("created_at"),
                    "redeemed_at": item.get("redeemed_at"),
                    "hour": item.get("hour"),
                    "attempts": item.get("attempts", 0),
                    "last_error": item.get("last_error", ""),
                    "nickname": item.get("nickname"),
                }
                for item in sorted(self._items, key=lambda value: value.get("created_at") or "")
            ]

    def summary(self) -> Dict[str, int]:
        with self._lock:
            return {
                "pending_redeems": sum(1 for item in self._items if item.get("status") in ("pending", "sending")),
                "rejected_redeems": sum(1 for item in self._items if item.get("status") == "rejected"),
            }

    def _get(self, queue_id: str) -> Dict[str, Any]:
        for item in self._items:
            if item.get("queue_id") == queue_id:
                return item
        raise KeyError(queue_id)

    def mark_done(self, queue_id: str, claim: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            item = self._get(queue_id)
            item["status"] = "done"
            item["last_error"] = ""
            if claim:
                item["nickname"] = claim.get("nickname") or item.get("nickname")
                item["hour"] = claim.get("hour") or item.get("hour")
                item["redeemed_at"] = claim.get("redeemed_at") or item.get("redeemed_at")
            item.pop("code", None)
            self._save()

    def mark_rejected(self, queue_id: str, reason: str) -> None:
        with self._lock:
            item = self._get(queue_id)
            item["status"] = "rejected"
            item["last_error"] = str(reason or "Cloud rejected the redeem.")
            item.pop("code", None)
            self._save()

    def mark_attempt(self, queue_id: str, reason: str) -> None:
        with self._lock:
            item = self._get(queue_id)
            item["attempts"] = int(item.get("attempts", 0)) + 1
            item["last_error"] = str(reason or "Cloud unavailable.")
            item["status"] = "pending"
            self._save()

    def dismiss(self, queue_id: str) -> None:
        with self._lock:
            item = self._get(queue_id)
            if item.get("status") not in ("done", "rejected"):
                raise RedeemQueueConflict("Only a done or rejected redeem can be dismissed.")
            item["status"] = "dismissed"
            item.pop("code", None)
            self._save()

    def flush(self, client: Any, cache: Optional[QuizSyncCache] = None) -> Dict[str, Any]:
        with self._flush_lock:
            self.last_error = ""
            with self._lock:
                pending = [dict(item) for item in self._items if item.get("status") == "pending"]
            for item in pending:
                queue_id = item.get("queue_id")
                code = item.get("code")
                if not code:
                    self.mark_rejected(queue_id, "Queue entry is missing its claim code.")
                    continue
                try:
                    result = client.redeem_claim(
                        code,
                        item.get("idempotency_key"),
                        redeemed_at=item.get("redeemed_at"),
                    )
                except QuizCloudError as exc:
                    body = exc.body or {}
                    if exc.status == 409 and body.get("reason") == "already_redeemed" and body.get("same_idempotency_key"):
                        self.mark_done(queue_id, body.get("claim") or {})
                        if cache is not None:
                            cache.mark_redeemed(code, (body.get("claim") or {}).get("redeemed_at") or item.get("redeemed_at") or "")
                    elif exc.status in (400, 404, 409):
                        self.mark_rejected(queue_id, exc.message)
                    else:
                        self.mark_attempt(queue_id, exc.message)
                        self.last_error = exc.message
                    continue
                except Exception as exc:
                    self.mark_attempt(queue_id, f"Cloud redeem failed: {exc}")
                    self.last_error = f"Cloud redeem failed: {exc}"
                    continue
                self.mark_done(queue_id, result if isinstance(result, dict) else {})
                if cache is not None:
                    redeemed_at = (result or {}).get("redeemed_at") if isinstance(result, dict) else None
                    cache.mark_redeemed(code, redeemed_at or item.get("redeemed_at") or "")
            return {**self.summary(), "last_error": self.last_error}
