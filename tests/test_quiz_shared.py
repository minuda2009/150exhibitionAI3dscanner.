"""Shared quiz-core tests: question sync, nickname filter, Colombo time, draw pool."""

from __future__ import annotations

import json
import random
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.quiz_data import QUIZ_QUESTIONS, QuizStore
from backend.quiz_nickname import clean_nickname
from backend.quiz_questions import QUESTION_MIX, pick_round
from backend.quiz_time import (
    colombo_hour_key,
    format_colombo_time,
    next_colombo_hour_boundary,
)

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "quiz-web" / "data"


def test_questions_json_is_in_sync() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/sync_quiz_questions.py", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_questions_json_schema() -> None:
    questions = json.loads((DATA / "questions.json").read_text(encoding="utf-8"))
    assert len(questions) == 20
    assert len({q["id"] for q in questions}) == len(questions)
    for question in questions:
        assert question["difficulty"] in {"easy", "medium", "hard"}
        assert len(question["options"]) == 4
        assert 0 <= int(question["answer_index"]) < 4


def test_nickname_cases_match_shared_expectations() -> None:
    cases = json.loads((DATA / "nickname-cases.json").read_text(encoding="utf-8"))
    for case in cases:
        result = clean_nickname(case["input"])
        assert result.ok is case["ok"], case
        if case["ok"]:
            assert result.nickname == case["nickname"], case
            assert result.reason is None
        else:
            assert result.nickname == ""
            assert result.reason == case["reason"], case


def test_colombo_hour_boundaries() -> None:
    assert colombo_hour_key(datetime(2026, 12, 15, 18, 29, tzinfo=timezone.utc)) == "2026-12-15T23"
    assert colombo_hour_key(datetime(2026, 12, 15, 18, 30, tzinfo=timezone.utc)) == "2026-12-16T00"

    submitted = datetime(2026, 12, 15, 8, 35, tzinfo=timezone.utc)  # 14:05 Colombo
    assert next_colombo_hour_boundary(submitted) == datetime(
        2026, 12, 15, 9, 30, tzinfo=timezone.utc
    )
    assert format_colombo_time(datetime(2026, 12, 15, 9, 30, tzinfo=timezone.utc)) == "15:00"


def test_round_is_three_easy_three_medium_two_hard() -> None:
    rng = random.Random(7)
    for _ in range(50):
        picked = pick_round(QUIZ_QUESTIONS, QUESTION_MIX, rng)
        assert len(picked) == 8
        assert len({q["id"] for q in picked}) == 8
        assert sum(1 for q in picked if q["difficulty"] == "easy") == 3
        assert sum(1 for q in picked if q["difficulty"] == "medium") == 3
        assert sum(1 for q in picked if q["difficulty"] == "hard") == 2


def test_round_fails_when_a_difficulty_is_short() -> None:
    no_hard = [q for q in QUIZ_QUESTIONS if q["difficulty"] != "hard"]
    with pytest.raises(ValueError, match="Need 2 hard"):
        pick_round(no_hard, QUESTION_MIX, random.Random(1))


def test_quiz_store_uses_shared_filter_and_colombo_hour(tmp_path: Path) -> None:
    store = QuizStore(tmp_path / "quiz_leaderboard.json", question_count=8)
    round_data = store.public_questions()
    assert len(round_data["questions"]) == 8
    assert all("answer_index" not in q for q in round_data["questions"])

    ids = [q["id"] for q in round_data["questions"]]
    with pytest.raises(ValueError, match="Nickname not allowed"):
        store.submit("admin", [0] * 8, ids)

    result = store.submit("Minuda", [0] * 8, ids)
    assert result["nickname"] == "Minuda"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}", result["leaderboard"][0]["hour_bucket"])


def test_quiz_config_defaults() -> None:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    assert cfg["quiz"]["draw_mode"] == "operator"
    assert cfg["quiz"]["claim_window_minutes"] == 10
