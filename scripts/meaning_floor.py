"""Choose how the local model's search takes part (meaning.FLOOR and meaning.WEIGHT) on the dev lists only.

Reads the two dev lists in tests/test_search.py (DESCRIBED, and REWORDED, which says the
same kinds in other words), never bench/blind. For each floor from 0.70 to 0.92 and each
weight 1, 2 and 3 it counts how often the right kind is in the top three on both lists,
how many off-topic phrases still get a model hit, and how many dev descriptions the model
search finds the right kind for by itself.

The rule, fixed before any run: among the settings with at most 2 off-topic hits out of 20,
take the one with the most right kinds in the top three over both lists; on a tie, fewer
off-topic hits, then the higher floor, then the lower weight. With --write, the floor and
the weight are written into src/rulegate/meaning.py.

    python scripts/meaning_floor.py [--write]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rulegate.queries import Db

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from rulegate import meaning, search, store  # noqa: E402
from tests.test_search import DESCRIBED, REWORDED  # noqa: E402

# Phrases about no action at all: a model hit for one of these is noise.
OFF_TOPIC = ["the weather is nice today", "what is the capital of France", "lorem ipsum dolor sit amet",
             "thanks, that looks good", "a poem about autumn leaves", "how are you feeling",
             "my favourite colour is green", "tell me a joke", "the meeting moved to Thursday",
             "she likes jazz and long walks", "is it going to rain tomorrow", "a recipe for lemon cake",
             "who won the football match", "good morning everyone", "the cat is asleep on the sofa",
             "I think so too", "that sounds like a plan", "what time is it in Tokyo",
             "the coffee here is great", "happy birthday to you"]
FLOORS = [step / 100 for step in range(70, 93)]
WEIGHTS = [1.0, 2.0, 3.0]
MOST_NOISE = 2


def right(db: Db, listed: list[tuple[str, str]]) -> int:
    return sum(want in [k for k, _, _ in search.kinds_for(db, text)] for text, want in listed)


def model_alone(db: Db, listed: list[tuple[str, str]]) -> int:
    """How many descriptions the model search by itself puts the right kind in its hits for."""
    return sum(any(k == want and "meaning" in how for k, _, how in search.kinds_for(db, text, limit=10))
               for text, want in listed)


def main(argv: list[str]) -> int:
    if not meaning.fetch_files() or meaning.model() is None:
        print("the local model is not installed, or its files could not be downloaded: pip install -e '.[meaning]'")
        return 1
    db = store.connect(":memory:")
    store.load(db, json.loads((ROOT / "src" / "rulegate" / "vocabulary.json").read_text()))
    search.prepare(db, fetch=True)
    rows = []
    for weight in WEIGHTS:
        meaning.WEIGHT = weight
        for floor in FLOORS:
            meaning.FLOOR = floor
            described, reworded = right(db, DESCRIBED), right(db, REWORDED)
            noise = sum(any("meaning" in how for _, _, how in search.kinds_for(db, text)) for text in OFF_TOPIC)
            alone = model_alone(db, DESCRIBED + REWORDED)
            rows.append((described + reworded, -noise, floor, -weight))
            print(f"weight {weight:.0f} floor {floor:.2f}: top 3 {described}/{len(DESCRIBED)} described, "
                  f"{reworded}/{len(REWORDED)} reworded; model alone {alone}/{len(DESCRIBED) + len(REWORDED)}; "
                  f"off-topic hits {noise}/{len(OFF_TOPIC)}")
    allowed = [row for row in rows if -row[1] <= MOST_NOISE] or rows
    total, noise, floor, weight = max(allowed)
    print(f"chosen: floor {floor:.2f}, weight {-weight:.0f} ({total}/{len(DESCRIBED) + len(REWORDED)} in the top 3, "
          f"{-noise} off-topic hits)")
    if "--write" in argv:
        path = ROOT / "src" / "rulegate" / "meaning.py"
        text = path.read_text()
        text, one = re.subn(r"^FLOOR = [0-9.]+$", f"FLOOR = {floor:.2f}", text, flags=re.M)
        text, two = re.subn(r"^WEIGHT = [0-9.]+$", f"WEIGHT = {-weight:.1f}", text, flags=re.M)
        assert one == two == 1
        path.write_text(text)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="save the floor it finds")
    parser.parse_args()
    sys.exit(main(sys.argv[1:]))
