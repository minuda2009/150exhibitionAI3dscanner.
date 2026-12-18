"""Write or check quiz-web/data/questions.json from backend/quiz_data.py.

TODO: when the question pool grows to 60+, keep every question tagged
easy/medium/hard and keep the 3 easy / 3 medium / 2 hard round mix.

How to run:
  python scripts/sync_quiz_questions.py --write
  python scripts/sync_quiz_questions.py --check
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.quiz_data import QUIZ_QUESTIONS  # noqa: E402

TARGET = ROOT / "quiz-web" / "data" / "questions.json"


def render() -> str:
    return json.dumps(QUIZ_QUESTIONS, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--write", action="store_true", help="Write questions.json.")
    action.add_argument("--check", action="store_true", help="Fail if questions.json is out of date.")
    args = parser.parse_args()

    expected = render()
    if args.write:
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        TARGET.write_text(expected, encoding="utf-8")
        print(f"Wrote {TARGET.relative_to(ROOT)}")
        return 0

    if not TARGET.exists():
        print(f"{TARGET.relative_to(ROOT)} is missing; run --write")
        return 1
    if TARGET.read_text(encoding="utf-8") != expected:
        print(f"{TARGET.relative_to(ROOT)} is out of date; run --write")
        return 1
    print(f"{TARGET.relative_to(ROOT)} is in sync")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
