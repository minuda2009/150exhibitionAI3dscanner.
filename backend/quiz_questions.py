"""Round selection for the quiz question pool.

TODO: expand the pool to 60+ questions with easy/medium/hard tags. The round
mix stays 3 easy, 3 medium and 2 hard (8 questions).
"""

from __future__ import annotations

import random
from typing import Any, Dict, List, Mapping, Optional, Sequence

QUESTION_MIX: Dict[str, int] = {"easy": 3, "medium": 3, "hard": 2}
QUESTION_COUNT = sum(QUESTION_MIX.values())


def pick_round(
    questions: Sequence[Mapping[str, Any]],
    mix: Optional[Mapping[str, int]] = None,
    rng: Any = random,
) -> List[Mapping[str, Any]]:
    counts = mix or QUESTION_MIX
    picked: List[Mapping[str, Any]] = []
    for difficulty, needed in counts.items():
        pool = [q for q in questions if q.get("difficulty") == difficulty]
        if len(pool) < needed:
            raise ValueError(
                f"Need {needed} {difficulty} questions, only {len(pool)} available"
            )
        picked.extend(rng.sample(pool, needed))
    rng.shuffle(picked)
    return picked
