"""Record the demo video from the real browser demo: one story, burned-in subtitles, narration.

    python scripts/make_video.py                  # writes video/rulegate-demo.mp4
    python scripts/make_video.py --check          # also prints the narration and each scene's start

The page is the one in web/, opened in a headless Chromium at 1280x720 and clicked
through the orchard samples; what it shows is what the page decides, frame by frame
(Chrome's screencast). The panel on the four ways in is filled from real runs of
`rulegate check`, `rulegate hook` and `rulegate mcp` on the same rule set, made when
the video is made. The delete test is read from bench/delete_matrix.json and the result
table from bench/results.json.

It opens on the page's tour (web/tour.js): one real task from the agent bench, the agent
alone beside the agent with Rulegate, then the walk behind the decision, Neo4j, the four
ways in and the delete test.

Narration: each line is a clip read by ElevenLabs in the narrator's voice (scripts/voice.py),
kept in video/voice/ and web/voice/, so the video is rebuilt with no key. A line with no clip
and no ELEVENLABS_API_KEY is spoken by macOS `say` (voice from RULEGATE_VOICE, default
Samantha); with neither, the video is silent. A scene lasts as long as its line. Needs ffmpeg.
RULEGATE_FAKE_VOICE=1 (the dry run) speaks each line as a tone of the same reading
length, so the narrated path is tried without `say`; such a video is never released.
"""

import argparse
import base64
import functools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))
import voice  # noqa: E402
EXAMPLE = ROOT / "examples" / "orchard" / "graph.json"
SAID = {"forbid": "block", "ask_first": "ask", "require_first": "do first", "allow": "allow", "guide": "keep in mind"}
SIZE = {"width": 1280, "height": 720}
VOICE = os.environ.get("RULEGATE_VOICE", "Samantha")

# The subtitles get a band of their own under the page, so they never cover a tab, a
# panel title or the rule card: the page is drawn in the 1280 x 636 above it.
BAND = 84
OVERLAY_CSS = f"""
html, body {{ height: calc(100vh - {BAND}px) !important; }}
main, #matrix-view, #watch-view {{ height: calc(100vh - 52px - {BAND}px) !important; min-height: 0 !important; }}
/* The tour's own caption and buttons give way to the video's subtitle band. */
#t-foot {{ display: none !important; }}
#v-cap {{ position: fixed; left: 0; right: 0; bottom: 0; height: {BAND}px; display: flex; align-items: center;
  justify-content: center; white-space: nowrap; background: #0b1120; border-top: 1px solid #2c3954; color: #fff;
  font: 600 30px/1.2 "Avenir Next", system-ui, sans-serif; z-index: 99; }}
#v-panel {{ position: fixed; inset: 52px 0 {BAND}px 0; background: #121a2b; color: #e8e8e8; z-index: 98;
  padding: 22px 40px; font: 15px/1.4 system-ui, sans-serif; display: none; }}
#v-panel.on {{ display: block; }}
#v-panel h2 {{ margin: 0 0 14px; font-size: 22px; }}
#v-panel .ways {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; }}
#v-panel h3 {{ margin: 0 0 6px; font-size: 16px; color: #f2c14e; }}
#v-panel pre {{ margin: 0; white-space: pre-wrap; word-break: break-word; font: 12.5px/1.35 ui-monospace, Menlo, monospace;
  background: #191c22; padding: 10px; border-radius: 8px; height: 360px; overflow: hidden; }}
#v-panel table {{ border-collapse: collapse; font-size: 19px; margin-bottom: 18px; }}
#v-panel td, #v-panel th {{ padding: 6px 18px; border-bottom: 1px solid #333; text-align: left; }}
#v-panel th {{ color: #f2c14e; font-weight: 600; }}
#v-panel table.read {{ font-size: 15px; }} #v-panel table.read td {{ padding: 5px 12px; vertical-align: top; }}
#v-panel .note {{ color: #9aa3ad; margin: 6px 0; }} #v-panel code {{ font: 17px ui-monospace, Menlo, monospace; color: #f2c14e; }}
#v-panel .learn p {{ font-size: 20px; margin: 0 0 16px; }} #v-panel .said {{ color: #8fd3ff; }}
#v-panel .v {{ font-size: 22px; margin-left: 12px; }}
#v-panel .title-card {{ height: 100%; display: flex; flex-direction: column; justify-content: center; padding-left: 90px; }}
#v-panel .title-card p {{ margin: 0; font: 700 76px/1.08 "Avenir Next Condensed", "Avenir Next", system-ui, sans-serif; }}
#v-panel .title-card p + p {{ color: #f0883e; }}
#v-panel svg.ways {{ width: 100%; height: 520px; }}
#v-panel .end-card p {{ margin: 0; font: 700 84px/1.1 "Avenir Next Condensed", "Avenir Next", system-ui, sans-serif; }}
#v-panel .end-card p + p {{ font: 34px ui-monospace, Menlo, monospace; color: #f5c542; margin-top: 18px; }}
#v-panel svg.ways rect {{ fill: #19233a; stroke: #66738f; stroke-width: 2; }}
#v-panel svg.ways .core rect {{ stroke: #f5c542; stroke-width: 3; }}
#v-panel svg.ways text {{ fill: #e9edf5; font: 26px "Avenir Next", system-ui, sans-serif; text-anchor: middle; }}
#v-panel svg.ways text.sub {{ fill: #9aa6bd; font-size: 20px; }}
#v-panel svg.ways .arrow {{ stroke: #f5c542; stroke-width: 4; fill: none; stroke-dasharray: 800; stroke-dashoffset: 800;
  animation: v-draw .6s ease-out forwards; }}
@keyframes v-draw {{ to {{ stroke-dashoffset: 0; }} }}
#v-panel .neo4j {{ height: 100%; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px; }}
#v-panel .neo4j img {{ max-width: 100%; max-height: 500px; border-radius: 10px; border: 2px solid #2c3954; }}
#v-panel .neo4j p {{ margin: 0; font-size: 20px; color: #9aa6bd; }}
#arms .arm.v-lit {{ outline: 4px solid #f5c542; outline-offset: 2px; }}
/* The Relate shot: the Cypher view read from across the room. */
#decision.with-cypher #cypher {{ font-size: 15px; }} #decision.with-cypher #cypher h4 {{ font-size: 16px; }}
#decision.with-cypher #cypher .stmt {{ max-height: 150px; }}
"""


class Quiet(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".mjs": "text/javascript", ".wasm": "application/wasm"}

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    request_queue_size = 128


def run(args, cwd, stdin=None):
    done = subprocess.run([sys.executable, "-m", "rulegate.cli", *args], cwd=cwd, input=stdin,
                          capture_output=True, text=True, timeout=120)
    return (done.stdout + done.stderr).strip()


DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ][0-9:.]+Z?)?\s*")


def undated(value):
    """The same value with no dates in it: the plan wants none on screen."""
    if isinstance(value, dict):
        return {k: undated(v) for k, v in value.items() if not (isinstance(v, str) and DATE.fullmatch(v))}
    if isinstance(value, list):
        return [undated(v) for v in value]
    return DATE.sub("", value) if isinstance(value, str) else value


def compact(reply):
    """An MCP reply as one line per field, empty fields left out, so it fits its column on screen."""
    lines = [f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in reply.items() if value not in ([], {}, "", None)]
    return "\n".join(lines) + ("\n(empty fields left out)" if len(lines) < len(reply) else "")


def four_ways():
    """Real output of the hook, the command line and MCP on the orchard rules."""
    with tempfile.TemporaryDirectory() as folder:
        run(["init", "--rules", str(EXAMPLE)], folder)
        command = "rm src/app.py"
        cli_out = f"$ rulegate check \"{command}\"\n" + run(["check", command], folder)
        call = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": folder, "session_id": "video"}
        hook = json.loads(run(["hook"], folder, json.dumps(call)) or "{}")
        reason = hook.get("hookSpecificOutput", {})
        hook_out = "PreToolUse: Bash " + command + "\n\n" + json.dumps(reason, indent=1)
        if shutil.which("relate"):
            messages = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "video", "version": "0"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": "why_rule", "arguments": {"id": "backup-before-delete"}}}]
            out = run(["mcp"], folder, "".join(json.dumps(m) + "\n" for m in messages))
            replies = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
            text = next((r["result"]["content"][0]["text"] for r in replies if r.get("id") == 1), "{}")
            mcp_out = "tools/call why_rule\n  id: backup-before-delete\n\n" + compact(undated(json.loads(text)))
        else:
            mcp_out = "(needs the relate command)"
    return undated(cli_out), undated(hook_out), mcp_out


def recorded(path):
    """A model stand-in that replays a saved reply. Marks it stale when the prompt has changed since it was recorded."""
    from rulegate import llm

    replay, saved, state = llm.Recorder(path, "replay"), json.loads(Path(path).read_text()), {"stale": False}

    def complete(system, prompt):
        try:
            return replay(system, prompt)
        except llm.ModelError:
            state["stale"] = True  # still a real reply, but to an older prompt: the script says so and fails
            return saved["reply"]

    return complete, state, saved["model"]


def place(scope):
    return "everywhere" if scope == "global" else "whole repo" if scope.startswith("repo:") else scope.split(":", 1)[-1] + "/"


def reading():
    """What the reader made of the orchard rule files, from the recorded model reply."""
    from rulegate import reader

    files = ROOT / "examples" / "orchard" / "files"
    vocabulary = json.loads((ROOT / "examples" / "orchard" / "vocabulary.json").read_text())
    complete, state, model = recorded(ROOT / "examples" / "orchard" / "recordings" / "read.json")
    rule_set, proposals, _ = reader.read(reader.discover(files, files / "home"), vocabulary, complete, files, files / "home", "orchard")
    sources = {s["id"]: s["file"] for s in rule_set["sources"]}
    rows, seen = [], set()
    def order(rule):
        # The video's one story is the backup rule, so rules about deleting come first, the backup rule at the top.
        file = sources.get(rule["source"], "")
        deletes = any("delete" in g for g in rule["governs"])
        return ("backup" not in rule["requires"], not deletes, file != "AGENTS.md", file.startswith((".", "~")), file,
                rule.get("line") or 0)

    for rule in sorted(rule_set["rules"], key=order):
        shape = (rule["effect"], rule["scope"])
        if shape in seen or len(rows) == 8:
            continue
        seen.add(shape)
        detail = ", ".join(rule["governs"])
        if rule["requires"]:
            detail += " after " + ", ".join(rule["requires"])
        if rule["only_for"]:
            detail += " on " + ", ".join(r.replace("_", " ") for r in rule["only_for"])
        where = f"{sources.get(rule['source'], rule['source'])}:{rule.get('line') or ''}"
        rows.append((where, rule["text"], SAID.get(rule["effect"], rule["effect"]), detail, place(rule["scope"])))
    proposed = [f"{p['rule']} may replace {p['replaces']}: proposed, not applied" for p in proposals]
    return rows, proposed, model, state["stale"]


def learning():
    """The learn story from tests/test_learn.py, run on a copy of the orchard repository with the recorded reply."""
    from rulegate import learn
    from test_learn import STORY, orchard_repo, run as decide

    complete, state, model = recorded(ROOT / "examples" / "orchard" / "recordings" / "learn.json")
    with tempfile.TemporaryDirectory() as tmp:
        repo, db = orchard_repo(Path(tmp))
        before = decide(db, repo, STORY["action"])
        result = learn.learn(db, repo, STORY["correction"], STORY["session"], complete)
        after = decide(db, repo, STORY["action"])
    rule = result["rule"]
    story = {"action": STORY["action"], "before": before.upper(), "correction": STORY["correction"], "after": after.upper(),
             "rule": f"{rule['text']}  ({SAID.get(rule['effect'], rule['effect'])}, {place(rule['scope'])})",
             "where": f"{result['file']}:{rule.get('line') or ''}", "incident": undated(result["incident"]["text"])}
    return story, model, state["stale"]


def read_html(rows, proposed, model):
    esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;")  # noqa: E731
    html = (f"<h2>Where the graph comes from: one model call ({esc(model)}) reads the team's rule files</h2>"
            "<table class='read'><tr><th>file:line</th><th>the line</th><th>read as</th><th>where</th></tr>")
    html += "".join(f"<tr><td>{esc(w)}</td><td>{esc(t)}</td><td><b>{esc(e)}</b> {esc(d)}</td><td>{esc(sc)}</td></tr>"
                    for w, t, e, d, sc in rows)
    return html + "</table>" + "".join(f"<p class='note'>{esc(line)}</p>" for line in proposed)


def learn_html(story, model):
    esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;")  # noqa: E731
    return (f"<h2>A correction becomes a rule ({esc(model)})</h2><div class='learn'>"
            f"<p><code>$ {esc(story['action'])}</code> <b class='v'>{esc(story['before'])}</b></p>"
            f"<p class='said'>Owner: {esc(story['correction'])}</p>"
            f"<p>New rule in <code>{esc(story['where'])}</code>: {esc(story['rule'])}</p>"
            f"<p class='note'>because: {esc(story['incident'])}</p>"
            f"<p><code>$ {esc(story['action'])}</code> <b class='v'>{esc(story['after'])}</b></p></div>")


def rules(n):
    return f"{n} rule" if n == 1 else f"{n} rules"


def results():
    data = json.loads((ROOT / "bench" / "results.json").read_text())
    blind = data["blind"]
    names = {"allow": "allow", "do_first": "do this first", "ask": "ask the owner", "block": "block"}
    rows = [(names[k], blind["actions_by_type"][k], f"{math.floor(blind['correct_by_type'][k] * 1000) / 10:g}%") for k in names]
    actions = sum(blind["actions_by_type"].values())
    line = (f"On {len(blind['sets'])} rule sets it never saw, {actions} checked actions: every decision type was "
            f"at least {math.floor(min(blind['correct_by_type'].values()) * 1000) / 10:g}% right")
    line += ", and nothing was wrongly blocked." if blind["wrong_blocks"] == 0 else "."
    agents = []
    for key, label in (("agent", "all rule files in the prompt"), ("agent_start_files", "root rule files only")):
        if key in data:
            a = data[key]
            agents.append((label, a["plain"]["rule_breaks"], a["with_hook"]["rule_breaks"],
                           f"{a['plain']['tasks_done']}/{a['tasks']}", f"{a['with_hook']['tasks_done']}/{a['tasks']}"))
    hook_helped = [a for a in agents if a[2] < a[1]]
    if hook_helped:
        label, plain, hooked = hook_helped[-1][:3]
        line += f" An agent given {label} broke {rules(plain)} alone and {hooked or 'none'} with the hook."
    return rows, agents, line, data.get("agent", {}).get("model", "")


def table_html(rows, agents, model):
    html = "<h2>Results</h2><table><tr><th>decision</th><th>actions</th><th>right</th></tr>"
    html += "".join(f"<tr><td>{a}</td><td>{b}</td><td>{c}</td></tr>" for a, b, c in rows) + "</table>"
    if agents:
        html += "<table><tr><th>agent (" + model.split(" ")[0] + ")</th><th>rules broken: alone</th><th>with hook</th>"
        html += "<th>tasks done: alone</th><th>with hook</th></tr>"
        html += "".join("<tr>" + "".join(f"<td>{v}</td>" for v in a) + "</tr>" for a in agents) + "</table>"
    return html


def ways_html(cli_out, hook_out, mcp_out):
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;")  # noqa: E731
    cols = [("Claude Code hook", hook_out), ("command line", cli_out), ("MCP", mcp_out)]
    return ("<h2>One graph, four ways in: the hook, the command line, MCP, and this page</h2><div class='ways'>"
            + "".join(f"<div><h3>{t}</h3><pre>{esc(o)}</pre></div>" for t, o in cols) + "</div>")


def delete_test():
    """The saved delete test (bench/delete_matrix.py): its counts, and the two cases the video opens."""
    data = json.loads((ROOT / "bench" / "delete_matrix.json").read_text())
    cases = data["by_case"]

    def find(delete, target, backup):
        return next(i for i, c in enumerate(cases) if (c["delete"], c["target"], c["backup"]) == (delete, target, backup))

    return {"cases": len(cases), "ways": len({c["delete"] for c in cases}), "places": len({c["target"] for c in cases}),
            "summary": data["summary"],
            "missed": find("python_plain_statements", "a source file", "no backup"),
            "needless": find("rm -rf", "a cache", "no backup")}


REPO = "https://github.com/tony-workbench/rulegate"
# The last card: the name and where the code is.
END = f"<div class='title-card end-card'><p>Rulegate</p><p>{REPO}</p></div>"
# The rule graph after `relate push`, in Neo4j Browser (README, "Open it in Neo4j").
NEO4J = ("<div class='neo4j'><img src='/docs/img/neo4j-browser.png' alt='The backup-before-delete rule in Neo4j Browser'>"
         "<p>Neo4j Browser, after <code>relate push</code></p></div>")

# How `say` should read words the subtitles spell out.
SPOKEN = [("Rulegate", "Rule gate"), (".env", "dot env"), ("rm -rf", "R M dash R F"), ("git rm", "git R M"), ("app.py", "app dot P Y"),
          ("src", "source"), ("MCP", "M C P"), ("Neo4j", "Neo four J")]


def spoken(line):
    """The line as `say` gets it; the subtitle keeps the written form."""
    for written, said in SPOKEN:
        line = line.replace(written, said)
    return line


def phrases(line, most=8):
    """A spoken line cut into subtitle phrases of at most `most` words, at its punctuation where it can."""
    clauses = [c.strip() for c in re.split(r"(?<=[,.:;])\s+", line) if c.strip()]
    out = []
    for clause in clauses:
        words = clause.split()
        while len(words) > most:
            half = (len(words) + 1) // 2 if len(words) <= 2 * most else most
            out.append(" ".join(words[:half]))
            words = words[half:]
        if out and len(out[-1].split()) + len(words) <= most and not out[-1].endswith("."):
            out[-1] += " " + " ".join(words)
        else:
            out.append(" ".join(words))
    return out


def captions(line, seconds):
    """[(start in ms, phrase)]: each phrase shows for a share of the line as long as its words."""
    parts = phrases(line)
    total, at, out = sum(len(p.split()) for p in parts), 0, []
    for part in parts:
        out.append((int(at / total * seconds * 1000), part))
        at += len(part.split())
    return out


def ways_drawing():
    """One graph, four ways in, as a drawing: the graph in the middle, what asks it around it."""
    ways = [("Claude Code hook", 200, 150), ("rulegate check", 1000, 150), ("MCP", 200, 430), ("this page", 1000, 430)]
    svg = ["<svg viewBox='0 0 1200 580' class='ways'>"]
    for n, (name, x, y) in enumerate(ways):
        svg.append(f"<path class='arrow' style='animation-delay:{0.2 + n * 0.35:.2f}s' d='M {x + (135 if x < 600 else -135)} {y} L {600 + (-120 if x < 600 else 120)} {290 + (-30 if y < 290 else 30)}'/>")
        svg.append(f"<g class='way'><rect x='{x - 135}' y='{y - 34}' width='270' height='68' rx='10'/>"
                   f"<text x='{x}' y='{y + 8}'>{name}</text></g>")
    svg.append("<g class='core'><rect x='470' y='240' width='260' height='100' rx='14'/>"
               "<text x='600' y='284'>the rule graph</text><text class='sub' x='600' y='314'>in Relate</text></g></svg>")
    return "".join(svg)


def scenes(test):
    """The story, as (spoken line, what the page does, shortest length in seconds, on-screen title)."""

    def steps(*actions, gap=1400):
        def do(page):
            for n, action in enumerate(actions):
                if n:
                    page.wait_for_timeout(gap)
                action(page)
        return do

    def cypher(page):
        page.click("#cypher-toggle")
        page.wait_for_selector("#cypher .run")

    def panel(html):
        def show(page):
            page.evaluate("h => { const p = document.getElementById('v-panel'); p.innerHTML = h; p.classList.add('on'); }", html)
        return show

    def picture(html):
        def show(page):
            panel(html)(page)
            page.wait_for_function("[...document.querySelectorAll('#v-panel img')].every(i => i.complete && i.naturalWidth)")
        return show

    def matrix(page):
        page.click("#tab-matrix")
        page.wait_for_selector('#arms [data-arm="rulegate"] rect')

    def light(*arms):
        def do(page):
            page.evaluate("""arms => { document.getElementById('matrix-view').scrollTo(0, 0);
                for (const card of document.querySelectorAll('#arms .arm'))
                  card.classList.toggle('v-lit', arms.includes(card.dataset.arm)); }""", list(arms))
        return do

    def tour_step(first=False):
        def do(page):
            if not first:  # the button sits in the hidden tour footer
                page.evaluate("() => document.getElementById('t-next').click()")
        return do

    def walk(page):
        page.evaluate("() => window.dispatchEvent(new CustomEvent('rulegate:open', {detail: {tab: 'decide', command: 'cat .env'}}))")
        page.wait_for_function("document.querySelector('#sample-list button.current')?.title === 'cat .env'")

    s, cases = test["summary"], test["cases"]
    story = json.loads((ROOT / "web" / "story.json").read_text())
    tour = [(line["say"], tour_step(n == 0), 3.0, ROOT / "web" / "voice" / f"tour-{n + 1}.mp3")
            for n, line in enumerate(story["lines"])]
    return tour + [
        ("Here is that walk in the page, from cat .env to its rule.", walk, 5.0, None),
        ("Each decision is one Cypher query in Relate.", cypher, 4.5, None),
        ("Relate pushes the same graph to Neo4j; the same Cypher finds the same rules.", picture(NEO4J), 6.0, None),
        ("One rule graph answers the hook, the command line, MCP and this page.", panel(ways_drawing()), 5.0, None),
        (f"One rule, tested on {cases} deletes: an rm -rf hook let {s['rm-guard']['let through']} through, "
         f"Rulegate {s['rulegate']['let through']}.", steps(matrix, light("rm-guard", "rulegate"), gap=0), 7.0, None),
        ("Rulegate is open source. The link is on screen.", panel(END), 3.0, None),
    ]


def frame_listing(stamps, paths, finished):
    """ffmpeg's concat list: each frame lasts until the next one, and the last until the story ended.

    The screencast sends a frame only when the page changes, so a still last scene
    sends almost none; without `finished` it would flash by in half a second.
    """
    listing = []
    for n, (stamp, path) in enumerate(zip(stamps, paths)):
        end = stamps[n + 1] if n + 1 < len(stamps) else max(finished, stamp + 0.5)
        listing += [f"file '{path}'", f"duration {max(end - stamp, 0.001):.4f}"]
    listing.append(f"file '{paths[-1]}'")
    return "\n".join(listing) + "\n"


def encode_command(frames_txt, audio, offsets, out, length=None):
    """ffmpeg arguments that join the frames and lay each spoken line at its scene's start.

    `length` cuts the file at the end of the story. Without it the file runs on: the
    last image is listed twice (concat ignores the last entry's duration), and ffmpeg
    shows that repeat for as long as the frame before it, which once added 3.3 s of
    still picture to a 77.6 s story (the 92.8 s / 107.6 s gap of round 24 looks the same).
    """
    command = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(frames_txt)]
    if audio:
        for path in audio:
            command += ["-i", str(path)]
        delays = "".join(f"[{n + 1}:a]adelay={int(o * 1000)}|{int(o * 1000)}[a{n}];" for n, o in enumerate(offsets))
        mix = "".join(f"[a{n}]" for n in range(len(audio))) + f"amix=inputs={len(audio)}:normalize=0[a]"
        command += ["-filter_complex", delays + mix, "-map", "0:v", "-map", "[a]", "-c:a", "aac", "-b:a", "160k"]
    if length is not None:
        command += ["-t", f"{length:.3f}"]
    return command + ["-vf", "fps=30,format=yuv420p", "-c:v", "libx264", "-crf", "18", "-movflags", "+faststart", str(out)]


def write_narration(out, lines, offsets):
    """Beside the video: each line and when it starts, for scripts/check_narration.py."""
    text = "".join(f"{offset:.1f}\t{line}\n" for line, offset in zip(lines, offsets))
    Path(out).with_suffix(".narration.txt").write_text(text)


def fake_voice():
    return os.environ.get("RULEGATE_FAKE_VOICE") == "1"


def clip_for(line, kept=None):
    """The narrator's clip for `line`: at `kept` (a tour line), else in video/voice/ by its words."""
    import hashlib

    return kept or ROOT / "video" / "voice" / (hashlib.sha1(voice.spoken(line).encode()).hexdigest()[:12] + ".mp3")


def speak(line, out, kept=None):
    """Write the spoken line to `out` and return its length in seconds and the file used."""
    if fake_voice():
        seconds = len(line.split()) / 2.7
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        f"sine=frequency=330:sample_rate=22050:duration={seconds:.3f}", "-ac", "1", str(out)], check=True)
    else:
        try:
            out = voice.clip(line, clip_for(line, kept))
        except (RuntimeError, OSError) as error:
            if not shutil.which("say"):
                raise
            print(f"say reads this line ({error})", file=sys.stderr)
            subprocess.run(["say", "-v", VOICE, "-o", str(out), spoken(line)], check=True)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                           capture_output=True, text=True, check=True)
    return float(probe.stdout.strip()), out


def measure(path):
    """The written file's length as ffprobe reads it: the whole file, its picture and its sound.

    The script's own clock once said 92.8 s for a file that ffprobe read as 107.6 s,
    so the release check goes by the file, never by the clock.
    """
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,duration",
                            "-of", "json", str(path)], capture_output=True, text=True, check=True)
    return lengths_in(json.loads(probe.stdout))


def lengths_in(probe):
    """{'file': s, 'video': s, 'audio': s or None} from ffprobe's JSON."""
    found = {"file": float(probe["format"]["duration"]), "video": None, "audio": None}
    for stream in probe.get("streams", []):
        if stream.get("codec_type") in ("video", "audio") and stream.get("duration") not in (None, "N/A"):
            found[stream["codec_type"]] = float(stream["duration"])
    return found


def release_problems(seconds, stale, planned=None, audio=None, video=None):
    """Why a video cannot be the one we submit; empty when it can. `seconds` is ffprobe's length."""
    problems = []
    if stale:
        problems.append("Not for release: the reader or learn recording is older than its prompt. "
                        "Run python scripts/record_models.py first.")
    if not 60 <= seconds <= 120:
        problems.append(f"The video must run one to two minutes; this one runs {seconds:.1f} s (ffprobe).")
    if planned is not None and abs(seconds - planned) > 1.0:
        problems.append(f"The file runs {seconds:.1f} s but the scenes took {planned:.1f} s "
                        f"(picture {video if video is None else round(video, 1)} s, "
                        f"sound {audio if audio is None else round(audio, 1)} s): find the gap before release.")
    elif audio is not None and video is not None and abs(audio - video) > 1.0:
        problems.append(f"The sound runs {audio:.1f} s and the picture {video:.1f} s: they should end together.")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(ROOT / "video" / "rulegate-demo.mp4"))
    parser.add_argument("--check", action="store_true", help="print the narration and when each scene starts")
    args = parser.parse_args(argv)
    if not shutil.which("ffmpeg"):
        sys.exit("needs ffmpeg on PATH")
    import playwright.sync_api as playwright

    story = scenes(delete_test())
    clips = all(clip_for(line, kept).exists() for line, _, _, kept in story) or bool(os.environ.get("ELEVENLABS_API_KEY"))
    voiced = (fake_voice() or clips or (sys.platform == "darwin" and shutil.which("say"))) and shutil.which("ffprobe")
    work = Path(tempfile.mkdtemp(prefix="rulegate-video-"))
    lengths, talk, audio = [], [], []
    for n, (line, _, extra, kept) in enumerate(story):
        if voiced:
            seconds, used = speak(line, work / f"line{n}.aiff", kept)
            audio.append(used)
        else:
            seconds = len(line.split()) / 2.7
        talk.append(seconds)
        lengths.append(max(seconds + 0.6, extra, 3.0))

    server = Server(("127.0.0.1", 0), functools.partial(Quiet, directory=str(ROOT)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    frames, starts = [], []
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport=SIZE)
        page.goto(f"http://127.0.0.1:{server.server_port}/web/index.html?set=orchard")
        page.wait_for_function("document.body.dataset.ready === '1'", timeout=180_000)
        page.add_style_tag(content=OVERLAY_CSS)
        page.evaluate("() => { for (const id of ['v-cap', 'v-panel']) { const d = document.createElement('div'); d.id = id; document.body.append(d); } }")
        cdp = page.context.new_cdp_session(page)

        def frame(event):
            frames.append((event["metadata"]["timestamp"], base64.b64decode(event["data"])))
            try:
                cdp.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})
            except playwright.Error:
                pass  # a frame that arrives while the page closes

        cdp.on("Page.screencastFrame", frame)
        cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": 1280, "maxHeight": 720})
        page.wait_for_timeout(400)
        for (line, do, _, _), length, said in zip(story, lengths, talk):
            starts.append(time.time())  # screencast timestamps are seconds since the epoch too
            # One subtitle line at a time, phrase by phrase, as the line is spoken.
            page.evaluate("""cues => { const cap = document.getElementById('v-cap');
                for (const t of window.vCues || []) clearTimeout(t);
                document.getElementById('v-panel').classList.remove('on');
                window.vCues = cues.map(([at, text]) => setTimeout(() => { cap.textContent = text; }, at)); }""",
                          captions(line, said))
            began = page.evaluate("performance.now()")
            do(page)
            spent = (page.evaluate("performance.now()") - began) / 1000
            page.wait_for_timeout(max(0, length - spent) * 1000)
        finished = time.time()
        page.wait_for_timeout(300)
        cdp.send("Page.stopScreencast")
        page.wait_for_timeout(200)
        browser.close()
    server.shutdown()

    begin = frames[0][0]
    paths = []
    for n, (_, data) in enumerate(frames):
        paths.append(work / f"f{n:05d}.jpg")
        paths[-1].write_bytes(data)
    (work / "frames.txt").write_text(frame_listing([stamp for stamp, _ in frames], paths, finished))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    offsets = [s - begin for s in starts]
    planned = max(finished, frames[-1][0] + 0.5) - begin
    subprocess.run(encode_command(work / "frames.txt", audio, offsets, out, planned), check=True)
    write_narration(out, [line for line, _, _, _ in story], offsets)
    length = measure(out)
    sound = "none" if length["audio"] is None else f"{length['audio']:.1f} s"
    print(f"Wrote {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}: {length['file']:.1f} s by ffprobe "
          f"(picture {length['video']:.1f} s, sound {sound}; scenes took {planned:.1f} s), "
          f"{('a tone for each line (fake voice)' if fake_voice() else 'narrated') if voiced else 'silent (no clips, no say here)'}, {len(frames)} frames")
    if args.check:
        for (line, _, _, _), offset in zip(story, offsets):
            print(f"{offset:6.1f}s  {line}")
    shutil.rmtree(work, ignore_errors=True)
    problems = release_problems(length['file'], False, planned, length['audio'], length['video'])
    if fake_voice():
        problems.append("Not for release: the narration is a tone (RULEGATE_FAKE_VOICE=1).")
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
