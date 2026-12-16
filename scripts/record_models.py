"""Make the model recordings the tests replay: reading both example rule sets, and the learn story.

Needs a key (see the README). Run from the repository root:
    python scripts/record_models.py

It overwrites examples/*/recordings/*.json and prints, for each reading, how many
scenario steps the read rule set gets right. Then run pytest: it replays them.
"""

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from rulegate import cli, learn, llm, reader, store  # noqa: E402
from test_learn import STORY, orchard_repo, run  # noqa: E402
from test_scenarios import call_for, make_repo  # noqa: E402


def record_reading(name: str) -> None:
    files = ROOT / "examples" / name / "files"
    vocabulary = json.loads((ROOT / "examples" / name / "vocabulary.json").read_text())
    model = llm.Recorder(ROOT / "examples" / name / "recordings" / "read.json", "record")
    rule_set, proposals, problems = reader.read(reader.discover(files, files / "home"), vocabulary, model, files, files / "home", name)
    db = store.connect(":memory:")
    store.load(db, rule_set)
    right = total = 0
    with tempfile.TemporaryDirectory() as tmp:
        for session in json.loads((ROOT / "examples" / name / "scenarios.json").read_text())["sessions"]:
            repo = make_repo(ROOT / "examples" / name, Path(tmp) / session["name"].replace(" ", "-"))
            for step in session["steps"]:
                _, verdicts = cli.simulate(db, call_for(step, repo), repo, session["name"])
                total += 1
                right += [v.decision for v in verdicts] == step["expect"]
    print(f"{name}: read {len(rule_set['rules'])} rules with {model.model_name()}; {right}/{total} scenario steps right")
    for p in proposals:
        print(f"  proposed: {p['rule']} replaces {p['replaces']}")
    for problem in problems:
        print(f"  problem: {problem}")


def record_learning() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo, db = orchard_repo(Path(tmp))
        before = run(db, repo, STORY["action"])
        model = llm.Recorder(ROOT / "examples" / "orchard" / "recordings" / "learn.json", "record")
        result = learn.learn(db, repo, STORY["correction"], STORY["session"], model)
        after = run(db, repo, STORY["action"])
        print(f"learn: {result['rule']['id']} ({result['rule']['effect']}, {result['rule']['scope']}) with {model.model_name()}; "
              f"'{STORY['action']}' went from {before} to {after}")


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    # A model that keeps failing on one recording does not stop the others; the run still fails at the end.
    failed = []
    for name, job in (("orchard", lambda: record_reading("orchard")), ("clinic", lambda: record_reading("clinic")), ("learn", record_learning)):
        try:
            job()
        except llm.ModelError as problem:
            print(f"{name}: FAILED, {problem}")
            failed.append(name)
    if failed:
        sys.exit(f"not recorded: {', '.join(failed)}")
