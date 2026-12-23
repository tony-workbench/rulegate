"""Say whether what earlier steps of scripts/run_on_mac.sh made still fits the current code and prompts.

    python scripts/kept_outputs.py 5      # check what steps 1b to 4 made; print the first step to run again

`run_on_mac.sh --from N` keeps what the steps before N made. Kept outputs go stale when the code or
a prompt changes after they were made: the run of 2026-12-06 12:37 UTC kept step 4's reader
recordings from an older commit, and the fresh clone then refused them ("recorded from a different
prompt"). This script replays each kept output with no key and prints the number of the earliest
step whose output no longer fits (or N when all fit), with the reason on stderr. It writes nothing.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))

FAKE = "fake-dry-run"


def made_by_fake(paths: list[Path]) -> Path | None:
    """The first file the fake model made, outside a dry run (where everything is made by it)."""
    if os.environ.get("RULEGATE_FAKE_MODEL", "") not in ("", "0"):
        return None
    for path in paths:
        try:
            if FAKE in path.read_text():
                return path
        except (OSError, UnicodeDecodeError):
            continue
    return None


def step_1b() -> str | None:
    """The stores hold what the graphs say, and the blind list's result (made once) is there."""
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_stores.py"],
                          cwd=ROOT, capture_output=True, text=True)
    if done.returncode:
        return "the stores do not hold what examples/*/graph.json says (tests/test_stores.py fails)"
    return None


def step_4() -> str | None:
    """The reader and learn recordings replay for the current prompts, and none was made by the fake model."""
    from rulegate import llm, reader
    recordings = sorted((ROOT / "examples").glob("*/recordings/*.json"))
    if fake := made_by_fake(recordings):
        return f"{fake.relative_to(ROOT)} was made by the fake model"
    for name in ("orchard", "clinic"):
        files = ROOT / "examples" / name / "files"
        vocabulary = json.loads((ROOT / "examples" / name / "vocabulary.json").read_text())
        replay = llm.Recorder(ROOT / "examples" / name / "recordings" / "read.json", "replay")
        try:
            reader.read(reader.discover(files, files / "home"), vocabulary, replay, files, files / "home", name)
        except llm.ModelError as error:
            return f"{name}: {error}"
    from rulegate import learn
    from test_learn import STORY, orchard_repo, run
    with tempfile.TemporaryDirectory() as tmp:
        repo, db = orchard_repo(Path(tmp))
        run(db, repo, STORY["action"])  # the prompt names the session's last action
        try:
            learn.learn(db, repo, STORY["correction"], STORY["session"],
                        llm.Recorder(ROOT / "examples" / "orchard" / "recordings" / "learn.json", "replay"))
        except (llm.ModelError, learn.LearnError) as error:
            return f"learn: {error}"
    return None


def step_5() -> str | None:
    """Every agent recording replays and gives the table in bench/results.json; none was made by the fake model."""
    recordings = sorted((ROOT / "bench" / "agent" / "recordings").rglob("*.json"))
    if not recordings:
        return "there are no agent recordings"
    if fake := made_by_fake(recordings + [ROOT / "bench" / "results.json"]):
        return f"{fake.relative_to(ROOT)} was made by the fake model"
    done = subprocess.run([sys.executable, "-m", "bench.agent", "--check"], cwd=ROOT, capture_output=True, text=True)
    if done.returncode:
        return (done.stdout + done.stderr).strip().splitlines()[-1]
    return None


def step_6() -> str | None:
    reading = ROOT / "docs" / "self" / "recordings" / "read.json"
    if not reading.exists() or not (ROOT / ".rulegate").exists():
        return "this repository's own reading (docs/self/recordings, .rulegate) is not there"
    if made_by_fake([reading]):
        return "docs/self/recordings/read.json was made by the fake model"
    return None


CHECKS = [(1, step_1b), (4, step_4), (5, step_5), (6, step_6)]


def first_stale(start: int) -> int:
    for number, check in CHECKS:
        if number >= start:
            break
        try:
            reason = check()
        except Exception as error:  # anything that will not replay is stale, not a reason to stop the run
            reason = f"{type(error).__name__}: {error}"
        if reason:
            print(f"kept output of step {number} no longer fits: {reason}", file=sys.stderr)
            return number
    return start


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", type=int, help="the step the run would start at")
    print(first_stale(parser.parse_args().step))
