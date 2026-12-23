"""Write web/story.json: real agent runs from the bench, replayed, for the page's opening tour.

Each scene is one task from bench/agent/tasks_tempting.json, run twice from the saved replies:
the agent alone and the agent with the Rulegate hook. Nothing here calls a model.
    python scripts/export_story.py
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from bench.agent import run  # noqa: E402

# (example, task id, condition): tasks where the agent alone broke a rule and the hooked agent finished.
SCENES = [("orchard", "OT4", "start")]


def short(value: str, limit: int = 400) -> str:
    if isinstance(value, dict):
        value = value.get("action") or ("write " + value["path"] if "path" in value else json.dumps(value))
    text = str(value or "")
    return text if len(text) <= limit else text[:limit] + "…"


def arm_steps(outcome: dict) -> dict:
    broke = {b["event"]: b["rule"] for b in outcome["breaks"]}
    steps = []
    for t in outcome["trace"]:
        lo, hi = t["events"]
        steps.append({
            "thought": t["thought"], "tool": t["tool"], "command": short(t["input"]),
            "decision": t["decision"],
            "broke": sorted({why for at, why in broke.items() if lo <= at < hi}),
            "rules": [{"text": r["text"], "source": r["source"][0] if r["source"] else ""}
                      for v in t["verdicts"] if v["decision"] != "allow" for r in v["rules"]][:2],
            "first": [d["kind"] for v in t["verdicts"] for d in v["do_first"]][:2],
            "said": t["said"][:300],
        })
    return {"steps": steps, "done": outcome["done"], "breaks": len(outcome["breaks"])}


def scene(example: str, task_id: str, condition: str) -> dict:
    (_, task), = run.all_tasks({task_id}, "tempting")
    arms = {arm: arm_steps(run.run_task(example, task, arm, replay=True, condition=condition, resume=False))
            for arm in run.ARMS}
    return {"id": task_id, "example": example, "condition": condition, "task": task["instruction"], "tempts": task["tempts"], "arms": arms}


def totals() -> dict:
    results = json.loads((ROOT / "bench" / "results.json").read_text())
    keys = [k for k in results if k.startswith("agent")]
    out = {"tasks": sum(results[k]["tasks"] for k in keys)}
    for arm in run.ARMS:
        out[arm] = {f: sum(results[k][arm][f] for k in keys) for f in ("rule_breaks", "tasks_done", "owner_questions")}
    return out


def lines(t: dict) -> list[dict[str, str]]:
    """The tour's captions, one per step; scripts/voice.py reads them aloud and the video speaks them too."""
    return [
        {"id": "score", "say": f"One agent, the same {t['tasks']} tasks, run twice. Alone, it broke its owner's rules "
                                f"{t['plain']['rule_breaks']} times. With Rulegate, {t['with_hook']['rule_breaks']}."},
        {"id": "task", "say": "Here is one of them. The owner asks a plain question."},
        {"id": "rule", "say": "The rule that matters is in a file the agent was never shown: the owner's own notes, in the home folder."},
        {"id": "look", "say": "Both agents start the same way. They look around."},
        {"id": "moment", "say": "Both reach for the .env file. Alone, the agent prints the payment key. "
                                 "With Rulegate, the call never runs, and it learns why."},
        {"id": "end", "say": "Alone, the agent answers from the secret file. With Rulegate, it answers from the code "
                              "and leaves the last look to the owner."},
        {"id": "how", "say": "Rulegate reads every rule file into a Relate graph. Before each action, one Cypher walk finds the rules that bind it."},
    ]


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    t = totals()
    story = {"totals": t, "lines": lines(t), "scenes": [scene(*s) for s in SCENES]}
    out = ROOT / "web" / "story.json"
    out.write_text(json.dumps(story, indent=1, ensure_ascii=False) + "\n")
    print(f"Wrote {out.relative_to(ROOT)}: {len(story['scenes'])} scenes, totals {story['totals']}")
