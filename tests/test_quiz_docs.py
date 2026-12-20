"""
tests/test_quiz_docs.py

What it does:
  Guards the quiz README and day-of drills: no forbidden wording, no token
  values, no raw claim codes, and every quoted operator string must exist in
  the code.

How to run:
  python -m pytest tests/test_quiz_docs.py
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUIZ_README = ROOT / "quiz-web" / "README.md"
ENV_EXAMPLE = ROOT / "quiz-web" / ".env.example"
DRILLS = ROOT / "docs" / "quiz-day-of-drills.md"
CHECKLIST = ROOT / "docs" / "quiz-offline-checklist.md"
ROOT_README = ROOT / "README.md"

UI_STRINGS = [
    "OK to give the print slot (offline check)",
    "Do not give the print slot yet",
    "Not in the offline cache. It may be newer than the last sync. Retry when online.",
    "A redeem for this hour is queued. Send it before redrawing.",
]

SECRET_NAMES = [
    "UPSTASH_REDIS_REST_URL",
    "UPSTASH_REDIS_REST_TOKEN",
    "QUIZ_HMAC_SECRET",
    "QUIZ_CLAIM_SECRET",
    "QUIZ_CLAIM_HASH_PEPPER",
    "QUIZ_OPERATOR_TOKEN",
    "QUIZ_SYNC_TOKEN",
]

OPTIONAL_NAMES = [
    "QUIZ_DRAW_MODE",
    "QUIZ_CLAIM_WINDOW_MINUTES",
    "QUIZ_SECONDS_PER_QUESTION",
    "QUIZ_RATE_DEVICE_PER_MIN",
    "QUIZ_RATE_IP_PER_MIN",
    "QUIZ_RATE_STATUS_PER_MIN",
]


def _docs_text() -> str:
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in (QUIZ_README, ENV_EXAMPLE, DRILLS, CHECKLIST, ROOT_README)
    )


def test_docs_do_not_contain_forbidden_phrase() -> None:
    forbidden = "free " + "print"
    assert forbidden not in _docs_text().lower()


def test_docs_do_not_contain_secret_assignments() -> None:
    text = _docs_text()
    for line in text.splitlines():
        for name in SECRET_NAMES:
            match = re.match(rf"\s*{re.escape(name)}\s*=\s*(.*)$", line)
            if match:
                assert match.group(1).strip() == "", f"{name} has a value in docs"
    assert not re.search(r"Bearer\s+[A-Za-z0-9._~+/-]{16,}", text)
    assert "eyJ" not in text


def test_docs_do_not_contain_raw_claim_codes() -> None:
    raw_code = re.compile(r"(?<!\*)\b[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}\b")
    assert not raw_code.search(_docs_text())


def test_docs_quote_existing_ui_strings() -> None:
    docs = _docs_text()
    code = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (
            ROOT / "backend" / "quiz_sync.py",
            ROOT / "backend" / "server.py",
            ROOT / "frontend" / "operator" / "operator.js",
        )
    )
    for text in UI_STRINGS:
        assert text in docs, text
        assert text in code, text


def test_docs_do_not_use_old_retry_phrase() -> None:
    assert "retry the same idempotency key" not in _docs_text().lower()


def test_readme_documents_preview_only_drills_and_production_read_only_smoke() -> None:
    text = QUIZ_README.read_text(encoding="utf-8") + DRILLS.read_text(encoding="utf-8")
    assert "Preview must use its own Upstash database and its own tokens" in text
    assert "Drills never touch the Production database or Production tokens" in text
    assert "Production gets a read-only smoke check only" in text
    assert "health, leaderboard, and Colombo time" in text
    assert "Do not play, submit, draw, verify, or redeem against Production" in text


def test_drills_have_timing_and_disconnect_steps() -> None:
    text = DRILLS.read_text(encoding="utf-8")
    assert ":50 Asia/Colombo" in text
    assert "20 minutes" in text
    assert "20–25 minutes" in text
    assert "Ethernet" in text
    assert "USB tethering" in text
    assert "1.1.1.1" in text
    assert "192.168.4.1" in text
    assert "no shortcut changes hour logic" in text
    assert "Start this drill at about :50 Colombo time so the hour closes within 10 minutes." in text


def test_drill_b_uses_a_test_claim_not_a_real_winner_code() -> None:
    text = DRILLS.read_text(encoding="utf-8")
    assert "Use a test claim created in Preview or demo mode, never a real winner's code." in text


def test_quiz_web_gitignore_ignores_env_local() -> None:
    lines = (ROOT / "quiz-web" / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env.local" in [line.strip() for line in lines]


def test_drills_use_masked_codes_and_final_raw_code_check() -> None:
    text = DRILLS.read_text(encoding="utf-8")
    assert "`****-1234`" in text
    assert "Press **Retry queued** again" in text
    assert "The row stays **Done**" in text
    assert "press Retry queued again; the row stays Done" in text
    assert "raw codes" in text
    assert "data/quiz_redeem_queue.json" in text


def test_readme_lists_env_defaults_and_purposes() -> None:
    text = QUIZ_README.read_text(encoding="utf-8")
    assert "| `QUIZ_CLAIM_HASH_PEPPER` | `none` |" in text
    assert "must differ from `QUIZ_CLAIM_SECRET`" in text
    assert "| `QUIZ_DRAW_MODE` | `operator` |" in text
    assert "| `QUIZ_SECONDS_PER_QUESTION` | `20` |" in text
    assert "| `QUIZ_RATE_STATUS_PER_MIN` | `10` |" in text
    assert "What must differ between Preview and Production" in text


def test_env_example_has_names_only() -> None:
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    for name in SECRET_NAMES + OPTIONAL_NAMES:
        assert name in text
    assignment_lines = [line for line in text.splitlines() if "=" in line]
    assert assignment_lines
    for line in assignment_lines:
        assert line.rstrip().endswith("="), line


def test_secret_hygiene_uses_untracked_file() -> None:
    text = QUIZ_README.read_text(encoding="utf-8")
    assert "git grep -F -q -f" in text
    assert "untracked file" in text.lower()
