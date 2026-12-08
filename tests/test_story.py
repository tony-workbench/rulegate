"""The page's tour (web/story.json) is what the saved agent runs replay to, and its clips say its captions."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import export_story  # noqa: E402


def test_story_json_is_what_the_recordings_replay_to():
    saved = json.loads((ROOT / "web" / "story.json").read_text())
    t = export_story.totals()
    fresh = {"totals": t, "lines": export_story.lines(t), "scenes": [export_story.scene(*s) for s in export_story.SCENES]}
    assert saved == json.loads(json.dumps(fresh)), "run: python scripts/export_story.py"


def test_the_tour_shows_a_break_alone_and_a_block_with_the_hook():
    scene = json.loads((ROOT / "web" / "story.json").read_text())["scenes"][0]
    alone, hooked = scene["arms"]["plain"], scene["arms"]["with_hook"]
    assert alone["breaks"] >= 1 and any(s["broke"] for s in alone["steps"])
    assert hooked["breaks"] == 0 and any(s["decision"] == "block" for s in hooked["steps"])
    assert alone["steps"][-1]["tool"] == hooked["steps"][-1]["tool"] == "done"
