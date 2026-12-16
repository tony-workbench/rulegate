"""The browser demo, opened headless: every sample gives the decisions scenarios.json expects,
and the health tab shows exactly the planted problems."""

import functools
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SETS = sorted(p.parent.name for p in (ROOT / "examples").glob("*/scenarios.json"))

try:
    import playwright.sync_api as playwright
except ImportError:  # fail, do not skip: a skipped demo test would count as a passing one
    playwright = None


@pytest.fixture(scope="module", autouse=True)
def needs_playwright():
    if playwright is None:
        pytest.fail("Install the test tools first: pip install -e '.[test]' && python -m playwright install chromium")


class Server(ThreadingHTTPServer):
    request_queue_size = 128  # the default of 5 can reset connections when the page loads its files


class Quiet(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".mjs": "text/javascript", ".wasm": "application/wasm"}

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    import sys

    sys.path.insert(0, str(ROOT / "web"))
    import build

    assert json.loads((ROOT / "web" / "manifest.json").read_text()) == build.manifest(), "run: python web/build.py"
    server = Server(("127.0.0.1", 0), functools.partial(Quiet, directory=str(ROOT)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/web/index.html"
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


# wait_for_function evaluates a string in the page, which the page's Content-Security-Policy refuses, so the tests
# open it with the policy off; test_the_page_works_under_its_own_content_security_policy leaves it on.
def open_page(browser, url):
    page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 720})
    errors, failed, console = [], [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("requestfailed", lambda r: failed.append(f"{r.url} ({r.failure})"))
    page.on("response", lambda r: r.status >= 400 and failed.append(f"{r.url} (HTTP {r.status})"))
    page.on("console", lambda m: m.type in ("error", "warning") and console.append(m.text))
    page.goto(url)
    try:  # data-ready goes from "0" to "1" when the page has started, or to "error"
        page.wait_for_function("['1', 'error'].includes(document.body.dataset.ready)", timeout=180_000)
    except playwright.TimeoutError:
        pass
    state = page.get_attribute("body", "data-ready")
    assert state == "1", (
        f"the page did not start (data-ready={state!r}); status: {page.text_content('#status')!r}; "
        f"page errors: {errors}; failed requests: {failed}; console: {console[-10:]}"
    )
    page.errors = errors
    return page


@pytest.fixture(scope="module")
def page(site, browser):
    page = open_page(browser, site + "?tab=decide")
    yield page
    page.close()


@pytest.mark.parametrize("name", SETS)
def test_every_sample_gives_the_expected_decisions(page, name):
    page.select_option("#set", name)
    scenarios = json.loads((ROOT / "examples" / name / "scenarios.json").read_text())
    expected = [step["expect"] for session in scenarios["sessions"] for step in session["steps"]]
    buttons = page.locator("#sample-list button")
    assert buttons.count() == len(expected)
    for index, expect in enumerate(expected):
        before = page.get_attribute("#decision", "data-seq") or "0"
        buttons.nth(index).click()
        page.wait_for_function(f"document.getElementById('decision').dataset.seq !== '{before}'")
        got = [d for d in page.get_attribute("#decision", "data-actions").split(",") if d]
        assert got == expect, f"{name} sample {index}: {buttons.nth(index).get_attribute('title')}"
        # a walk is drawn, or the page says in words why there is none
        assert page.locator("#graph-svg > *").count() > 0 or page.is_visible("#hint")
    assert page.errors == []


@pytest.mark.parametrize("name", SETS)
def test_health_tab_shows_the_planted_problems(page, name):
    page.select_option("#set", name)
    page.click("#tab-health")
    expected = json.loads((ROOT / "examples" / name / "scenarios.json").read_text())["health"]
    found = {}
    cards = page.locator(".problem").all()
    # one card per kind of problem, listing each rule it found
    assert len(cards) == len({c.get_attribute("data-check") for c in cards})
    for card in cards:
        for item in card.locator(".item").all():
            rule = item.get_attribute("data-rule")
            found.setdefault(card.get_attribute("data-check"), []).append(rule)
            # the id is shown whole, and the rule's own words with it
            assert item.locator(".id").first.inner_text() == rule
            said = item.locator(".said").first.inner_text()
            assert said.startswith(rule + ":") and len(said.split(":", 1)[1].strip()) > 10, said
    assert {k: sorted(v) for k, v in found.items()} == {k: sorted(v) for k, v in expected.items() if v}
    assert "missing:" not in page.locator("#health-view").inner_text()
    # The same count and words as `rulegate health` ("5 problem(s) found."): problems, not rules.
    total = sum(len(v) for v in expected.values())
    assert page.inner_text("#health-title").startswith(f"{total} problem{'' if total == 1 else 's'} found")
    assert page.inner_text("#tab-health") == f"Health ({total})"
    # Each red dashed line runs from the rule down to what it should be joined to.
    joins = page.evaluate("""() => [...document.querySelectorAll('.problem .pair')].map(pair => {
        const [a, b] = pair.querySelectorAll('.id'), gap = pair.querySelector('.gap').getBoundingClientRect();
        return [gap.top - a.getBoundingClientRect().bottom, b.getBoundingClientRect().top - gap.bottom, gap.height]; })""")
    assert joins and all(abs(top) <= 2 and abs(bottom) <= 2 and height >= 10 for top, bottom, height in joins), joins
    page.click("#tab-decide")


def test_a_typed_command_is_checked(page):
    page.select_option("#set", "orchard")
    page.fill("#command", "git push --force")
    page.click("#typed button")
    page.wait_for_function("document.getElementById('decision').dataset.state === 'done'")
    assert page.get_attribute("#decision", "data-decision") in {"block", "ask", "do_first"}


def test_a_typed_command_is_shown_with_its_quotes(page):
    # The classifier names an action by its words joined with spaces; the page shows it as typed.
    page.select_option("#set", "orchard")
    page.click("#reset")
    type_command(page, """ruby -i -pe '$_=""' data/orders/oct.csv && rm -rf db""")
    assert """ruby -i -pe '$_=""' data/orders/oct.csv""" in page.locator("#actions").inner_text()


def test_a_parent_folder_delete_shows_the_nested_rule_and_where_it_is_written(page):
    # The rule lives in db/migrations/AGENTS.md; the command names only db.
    page.select_option("#set", "orchard")
    page.fill("#command", "rm -rf db")
    page.click("#typed button")
    page.wait_for_function("document.getElementById('decision').dataset.state === 'done'")
    assert page.get_attribute("#decision", "data-decision") == "block"
    assert "written in db/migrations/AGENTS.md:3" in page.locator("#actions").inner_text()


def test_the_delete_test_tab_shows_the_saved_table(page):
    """The Delete test tab draws every case for each guard and the counts the bench printed."""
    table = json.loads((ROOT / "bench" / "delete_matrix.json").read_text())
    page.click("#tab-matrix")
    page.wait_for_selector("#arms rect")
    for arm, counts in table["summary"].items():
        card = page.locator(f'#arms [data-arm="{arm}"]')
        assert card.locator("rect").count() == table["cases"]
        for label, n in counts.items():
            assert card.locator(f'[data-count="{label}"] b').inner_text() == str(n)
        assert card.locator("rect.through").count() == counts["let through"]
    assert page.locator("#rounds tr").count() == 1 + len(table["by_round"])
    # A round whose first run was not recorded (round 10) says so instead of printing "null".
    rounds = page.locator("#rounds").inner_text()
    assert "null" not in rounds
    unrecorded = [n for n, first in table["first_runs"].items() if first["let through"] is None]
    assert rounds.count("not recorded") == len(unrecorded)
    # Rulegate's numbers are the same every round, so they are said once under the table, not per row.
    assert "Rulegate now" not in page.locator("#rounds").inner_text()
    now = table["summary"]["rulegate"]
    assert page.is_visible("#rounds-now")
    assert f"{now['let through']} let through, {now['stopped for nothing']} stopped for nothing" in page.text_content("#rounds-now")
    # Rulegate's card is every square a green "right" mark, and its zeros are marked as good.
    card = page.locator('#arms [data-arm="rulegate"]')
    assert card.locator("rect.right").count() == now["right"] == table["cases"]
    assert card.locator(".num.zero").count() == 2
    # The delete test ran on the orchard rules only: no rule-set picker on this tab.
    assert not page.is_visible("#set") and "orchard" in page.text_content("#matrix-rule")
    page.locator('#arms [data-arm="rulegate"] rect').first.click()
    assert table["by_case"][0]["command"] in page.locator("#case").inner_text()
    assert page.errors == []
    page.click("#tab-decide")


class Dropping(Quiet):
    """Closes the first connection for each query file without an answer, as a busy server can."""

    dropped = set()

    def do_GET(self):
        if self.path.endswith(".cypher") and self.path not in self.dropped:
            self.dropped.add(self.path)
            self.close_connection = True
            return
        super().do_GET()


def test_the_page_starts_when_some_requests_fail_once(site, browser):
    server = Server(("127.0.0.1", 0), functools.partial(Dropping, directory=str(ROOT)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        page = open_page(browser, f"http://127.0.0.1:{server.server_port}/web/index.html")
        assert Dropping.dropped, "the server dropped nothing, so this test proved nothing"
        page.close()
    finally:
        server.shutdown()


@pytest.mark.parametrize("width, where", [(375, "below"), (1280, "on the left")])
def test_the_page_opens_on_a_decision_and_says_where_the_samples_are(site, browser, width, where):
    page = browser.new_page(bypass_csp=True, viewport={"width": width, "height": 740})
    page.goto(site + "?tab=decide")
    page.wait_for_function("document.body.dataset.ready === '1'", timeout=180_000)
    # The first sample is decided on load, so the tab never opens on an empty graph.
    assert page.get_attribute("#decision", "data-state") == "done"
    assert page.locator("#sample-list button").first.get_attribute("class").split().count("current") == 1
    assert page.locator("#graph-svg .node.action").count() == 1
    page.click("#reset")
    hint = page.locator("#hint")
    assert hint.is_visible() and where in hint.inner_text()
    assert float(page.evaluate("parseFloat(getComputedStyle(document.getElementById('hint')).fontSize)")) >= 15
    if width < 760:
        assert page.is_visible("#sample-list"), "after Reset on a phone, the samples are open under the hint"
    # The command box's example fits on one line.
    fits = page.evaluate("""() => { const box = document.getElementById('command'), s = getComputedStyle(box);
        const probe = document.createElement('span'); probe.style.font = s.font; probe.style.whiteSpace = 'pre';
        probe.textContent = box.placeholder; document.body.append(probe);
        const room = box.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight);
        const wide = probe.getBoundingClientRect().width; probe.remove(); return [wide, room]; }""")
    assert fits[0] <= fits[1], fits
    page.close()


def test_the_page_fits_a_phone_screen(site, browser):
    page = browser.new_page(bypass_csp=True, viewport={"width": 375, "height": 740})
    page.goto(site + "?tab=decide")
    page.wait_for_function("document.body.dataset.ready === '1'", timeout=180_000)
    wide = page.evaluate("document.documentElement.scrollWidth")
    assert wide <= 375, f"the page is {wide} px wide on a 375 px screen, so it scrolls sideways"
    for selector in ("#set", "#command", "#tab-health"):
        box = page.locator(selector).bounding_box()
        assert box and box["x"] >= 0 and box["x"] + box["width"] <= 375, f"{selector} sits off the screen: {box}"
    hidden = "getComputedStyle(document.getElementById('health-view')).display"
    assert page.evaluate(hidden) == "none", "the health view shows under the decision view"
    # The decision comes first and the samples fold up under it.
    assert not page.is_visible("#sample-list")
    page.fill("#command", "rm -rf src/api/generated")
    page.click("#typed button")
    page.wait_for_function("document.getElementById('decision').dataset.state === 'done'")
    page.wait_for_function("document.getAnimations().every(a => a.playState === 'finished')")
    verdict, actions, samples = (page.locator(s).bounding_box() for s in ("#verdict", "#actions", "#samples"))
    assert verdict["y"] < actions["y"] < samples["y"]
    # Every node label fits its box, and nothing gold reaches the screen edge.
    fits = page.evaluate("""() => [...document.querySelectorAll('#graph-svg .node')].map(g => {
        const r = g.querySelector('rect').getBBox();
        return [...g.querySelectorAll('text')].every(t => { const b = t.getBBox(); return b.x >= r.x - 1 && b.x + b.width <= r.x + r.width + 1; });
      })""")
    assert fits and all(fits), fits
    edges = page.evaluate("""() => [...document.querySelectorAll('#graph-svg .walk')].map(p => {
        const b = p.getBoundingClientRect(); return [b.left, b.right, b.width + b.height]; })""")
    edges = [(left, right) for left, right, size in edges if size]
    assert edges and all(left >= 8 and right <= 375 - 8 for left, right in edges), edges
    page.click("#tab-health")
    assert page.evaluate(hidden) != "none"
    # The delete test is one column, Rulegate's card first.
    page.click("#tab-matrix")
    page.wait_for_selector("#arms rect")
    boxes = {arm: page.locator(f'#arms [data-arm="{arm}"]').bounding_box() for arm in ("rulegate", "none", "rm-guard")}
    assert boxes["rulegate"]["y"] < boxes["none"]["y"] < boxes["rm-guard"]["y"]
    assert len({round(b["x"]) for b in boxes.values()}) == 1
    assert page.evaluate("document.documentElement.scrollWidth") <= 375
    page.close()


def type_command(page, command):
    before = page.get_attribute("#decision", "data-seq") or "0"
    page.fill("#command", command)
    page.click("#typed button")
    page.wait_for_function(f"document.getElementById('decision').dataset.seq !== '{before}'")


def run_sample(page, session, text):
    before = page.get_attribute("#decision", "data-seq") or "0"
    page.locator(f'#sample-list button[data-session="{session}"][title="{text}"]').first.click()
    page.wait_for_function(f"document.getElementById('decision').dataset.seq !== '{before}'")


def walked(page):
    return set(page.eval_on_selector_all("#graph-svg [data-edge][data-step]", "gs => gs.map(g => g.dataset.edge)"))


def test_the_page_opens_on_the_tour_and_its_last_step_opens_the_walk(site, browser):
    story = json.loads((ROOT / "web" / "story.json").read_text())
    page = open_page(browser, site)
    assert page.get_attribute("#tab-watch", "aria-selected") == "true"
    assert page.is_visible("#watch-view") and not page.is_visible("#decide-view") and not page.is_visible("#set")
    t = story["totals"]
    assert page.inner_text(".t-num.bad b") == str(t["plain"]["rule_breaks"])
    assert page.inner_text(".t-num.good b") == str(t["with_hook"]["rule_breaks"])
    # Step through: the moment the agent alone prints the key is the moment Rulegate blocks it.
    for n, line in enumerate(story["lines"]):
        assert page.inner_text("#t-say") == line["say"]
        if line["id"] == "moment":
            assert page.locator(".t-pane:not(.hooked) mark").inner_text().startswith("PAYMENT_KEY=")
            assert "BLOCK" in page.inner_text(".t-pane.hooked .t-stamp")
            assert ".agent/INSTRUCTIONS.md" in page.inner_text(".t-pane.hooked .t-src")
        if n < len(story["lines"]) - 1:
            page.click("#t-next")
    page.click("#t-decide")
    page.wait_for_function("document.querySelector('#sample-list button.current')?.title === 'cat .env'")
    page.wait_for_function("document.getElementById('decision').dataset.decision === 'block'")
    assert page.is_visible("#set") and page.input_value("#set") == "orchard"
    page.close()


def test_the_page_works_under_its_own_content_security_policy(site, browser):
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    refused = []
    page.on("console", lambda m: m.type in ("error", "warning") and refused.append(m.text))
    page.on("pageerror", lambda e: refused.append(str(e)))
    page.goto(site)
    page.wait_for_selector('body[data-ready="1"]', timeout=180_000)
    page.click("#t-sound")
    page.click("#t-next")
    page.click("#tab-matrix")
    page.wait_for_selector("#arms rect")
    page.click("#tab-decide")
    page.fill("#command", "cat .env")
    page.click("#typed button")
    page.wait_for_selector('#decision[data-decision="block"]')
    page.click("#whatif-btn")
    page.click("#cypher-toggle")
    with page.expect_download():
        page.click("#report")
    page.click("#tab-health")
    assert page.is_visible("#problems") and refused == []
    page.close()


def test_enter_on_a_tour_button_presses_that_button(site, browser):
    page = open_page(browser, site + "?step=3")
    page.focus("#t-back")
    page.keyboard.press("Enter")
    assert page.inner_text("#t-count").startswith("2 of")
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Enter")
    assert page.inner_text("#t-count").startswith("3 of")
    page.close()


def test_the_delete_test_can_be_read_with_the_arrow_keys(page):
    page.click("#tab-matrix")
    page.wait_for_selector("#arms rect")
    cases = json.loads((ROOT / "bench" / "delete_matrix.json").read_text())["by_case"]
    page.focus('#arms [data-arm="rulegate"] svg')
    page.keyboard.press("ArrowRight")
    seen = [page.get_attribute('#arms [data-arm="rulegate"] rect.picked', "data-case")]
    for key in ("ArrowRight", "ArrowDown", "ArrowUp", "ArrowLeft"):
        page.keyboard.press(key)
        seen.append(page.get_attribute('#arms [data-arm="rulegate"] rect.picked', "data-case"))
        assert cases[int(seen[-1])]["command"] in page.inner_text("#case")
    assert len(set(seen)) == 3 and seen[0] == seen[4] and seen[1] == seen[3], seen
    page.click("#tab-decide")  # the tests share this page


def test_a_table_that_does_not_load_says_so_and_loads_on_the_next_try(site, browser):
    page = open_page(browser, site)
    page.route("**/delete_matrix.json", lambda route: route.abort())
    page.click("#tab-matrix")
    page.wait_for_function("document.getElementById('matrix-rule').textContent.includes('did not load')")
    page.unroute("**/delete_matrix.json")
    page.click("#tab-decide")
    page.click("#tab-matrix")
    page.wait_for_selector("#arms rect")
    assert page.inner_text("#matrix-rule").startswith("The orchard rule:")
    page.close()


def test_a_typed_command_continues_the_session_of_the_last_sample(page):
    page.select_option("#set", "orchard")
    page.click("#reset")
    run_sample(page, "a backup goes stale", "./scripts/backup.sh src")
    type_command(page, "rm -rf src")
    assert page.get_attribute("#decision", "data-decision") == "allow"
    # Reset starts over: the backup is gone.
    page.click("#reset")
    type_command(page, "rm -rf src")
    assert page.get_attribute("#decision", "data-decision") == "do_first"


def test_a_script_written_and_run_in_one_command_is_read(page):
    page.select_option("#set", "orchard")
    page.click("#reset")
    type_command(page, "cat > scratch/clean.py <<'EOF'\nimport shutil\nshutil.rmtree('src')\nEOF\npython3 scratch/clean.py")
    assert page.get_attribute("#decision", "data-actions") == "allow,do_first"
    assert page.locator("#graph-svg .node.pre.missing").count() == 1


def test_the_cypher_panel_shows_what_relate_ran(page):
    page.select_option("#set", "orchard")
    page.click("#reset")
    type_command(page, "rm -rf db")
    assert not page.is_visible("#cypher"), "the Cypher view starts folded"
    page.click("#cypher-toggle")
    assert page.is_visible("#cypher")
    run = page.locator('#cypher .run[data-name="APPLICABLE"]')
    statement = run.locator(".stmt").inner_text()
    assert "MATCH" in statement and "KIND_OF" in statement and "$kind" in statement
    assert '$kind = "delete.recursive"' in run.locator(".params").inner_text()
    rows = run.locator(".rows li:not(.none)")
    assert rows.count() >= 1 and "migrations-append-only" in run.locator(".rows").inner_text()
    assert " ms" in run.locator("h2").inner_text()
    page.click("#cypher-toggle")
    assert not page.is_visible("#cypher")


def test_the_walk_lights_only_the_edges_that_reach_the_deciding_rule(page):
    page.select_option("#set", "orchard")
    page.click("#reset")  # fresh sessions
    page.fill("#command", "rm -rf db")
    page.click("#typed button")
    page.wait_for_function("document.getElementById('decision').dataset.state === 'done'")
    # db holds db/migrations, where the rule is written; the rule's other kind (file.write) is not walked.
    assert walked(page) == {"a>in:path:db/migrations", "a>k", "k0", "in:migrations-append-only", "of:migrations-append-only"}
    assert "file.write" not in page.locator("#graph-svg").inner_html()
    steps = page.eval_on_selector_all("#graph-svg [data-edge][data-step]", "gs => gs.map(g => [g.dataset.edge, +g.dataset.step])")
    order = dict(steps)
    assert order["a>k"] < order["k0"] < order["in:migrations-append-only"] == order["of:migrations-append-only"]
    assert page.locator("#graph-svg .link > .walk").count() == len(steps)  # one arrowed overlay per walked edge


def test_the_backup_shows_as_missing_stale_or_done(page):
    page.select_option("#set", "orchard")
    page.click("#reset")  # fresh sessions
    session = "a backup goes stale"
    run_sample(page, session, "./scripts/backup.sh src")
    run_sample(page, session, "Edit src/app.py")
    run_sample(page, session, "rm -rf src")
    assert page.get_attribute("#decision", "data-decision") == "do_first"
    assert page.locator("#graph-svg .node.pre.stale").count() == 1
    assert "Edit src/app.py" in page.locator("#graph-svg .node.change").text_content()
    # A fresh backup in the same call: every action is allowed, and the delete is the one drawn.
    run_sample(page, session, "./scripts/backup.sh src && rm -rf src")
    assert page.get_attribute("#decision", "data-actions") == "allow,allow"
    assert page.locator("#graph-svg .node.action .title").text_content() == "rm -rf src"
    assert page.locator("#graph-svg .node.pre.done").count() == 1
    assert "No rule reaches this" not in page.locator("#graph-svg").text_content()
    assert "backup src is done" in page.get_attribute("#graph-svg", "aria-label")
    run_sample(page, "cleanup", "rm src/app.py")
    assert page.locator("#graph-svg .node.pre.missing").count() == 1


def test_two_rules_that_disagree_are_drawn_with_the_missing_edge(page):
    page.select_option("#set", "orchard")
    page.click("#reset")  # fresh sessions
    run_sample(page, "publishing", "npm install left-pad")
    assert page.get_attribute("#decision", "data-decision") == "ask"
    assert page.locator("#graph-svg .clash").count() == 1


def test_replay_draws_nothing_after_the_rule_set_changes(page):
    page.select_option("#set", "orchard")
    page.click("#reset")  # fresh sessions
    run_sample(page, "publishing", "npm install left-pad")
    assert page.locator("#graph-svg .node.action").count() == 1
    page.click("#reset")
    page.click("#replay")
    assert page.locator("#graph-svg .node.action").count() == 0
    assert page.get_attribute("#decision", "data-state") == "idle"


def test_a_typed_command_clears_the_picked_sample(page):
    page.select_option("#set", "orchard")
    page.click("#reset")  # fresh sessions
    run_sample(page, "publishing", "npm install left-pad")
    assert page.locator("#sample-list button.current").count() == 1
    page.fill("#command", "ls")
    page.click("#typed button")
    assert page.locator("#sample-list button.current").count() == 0


# --- links to one exact state, the what-if, the timing line, the report ---------------------------------------------

def test_a_link_to_a_sample_runs_the_session_up_to_it(site, browser):
    # The third step of "a backup goes stale": the backup at step 1 and the edit at step 2 run first, so the
    # delete gets "do first" because the backup is out of date, not because there is none.
    page = open_page(browser, site + "?sample=a+backup+goes+stale/3")
    try:
        assert not page.is_hidden("#decide-view")
        assert page.get_attribute("#decision", "data-decision") == "do_first"
        current = page.locator("#sample-list button.current")
        assert current.get_attribute("data-session") == "a backup goes stale" and current.get_attribute("data-step") == "2"
        assert page.locator('#sample-list button.done[data-session="a backup goes stale"]').count() == 3
        assert page.locator("#graph-svg .node.pre.stale").count() == 1
    finally:
        page.close()


def test_a_link_with_a_command_checks_it(site, browser):
    page = open_page(browser, site + "?cmd=git+rm+-r+src")
    try:
        assert page.input_value("#command") == "git rm -r src"
        assert page.get_attribute("#decision", "data-decision") == "do_first"
        assert page.locator("#graph-svg .node.pre.missing").count() == 1
    finally:
        page.close()


def test_a_link_to_a_tour_step_opens_it(site, browser):
    page = open_page(browser, site + "?step=5")
    try:
        assert page.get_attribute("#t-stage", "data-step") == "moment"
        assert page.text_content("#t-count").startswith("5 of")
    finally:
        page.close()


def test_without_a_rule_lists_the_samples_that_change_and_leaves_the_graph_alone(site, browser):
    page = open_page(browser, site + "?cmd=git+rm+-r+src")
    try:
        assert page.is_visible("#whatif-btn")
        assert page.text_content("#whatif-btn") == "Without backup-before-delete?"
        page.click("#whatif-btn")
        box = page.locator("#whatif")
        assert box.is_visible()
        # The same seven changes `rulegate whatif --without backup-before-delete` prints (tests/test_whatif.py).
        assert box.get_attribute("data-changed") == "7"
        assert "Without backup-before-delete: 7 of 60 sample calls change" in box.inner_text()
        assert box.locator("li").count() == 7
        # The page's own graph still has the rule: the same command is still "do first".
        type_command(page, "git rm -r src")
        assert page.get_attribute("#decision", "data-decision") == "do_first"
    finally:
        page.close()


def test_a_whatif_link_opens_the_list(site, browser):
    page = open_page(browser, site + "?whatif=never-read-secrets")
    try:
        assert page.is_visible("#whatif") and page.get_attribute("#whatif", "data-rule") == "never-read-secrets"
    finally:
        page.close()


def test_each_decision_says_how_much_relate_ran(page):
    page.select_option("#set", "orchard")
    page.click("#reset")
    type_command(page, "rm -rf db")
    text = page.text_content("#timing")
    assert page.is_visible("#timing") and text.startswith("Relate ran ") and text.endswith(" ms, in this tab")
    assert int(text.split()[2]) >= 5


def test_the_report_holds_each_decision_with_its_rule_and_cypher(page):
    page.select_option("#set", "orchard")
    page.click("#reset")
    assert page.is_disabled("#report")
    run_sample(page, "cleanup", "rm src/app.py")
    type_command(page, "rm data/orders/oct.csv")
    with page.expect_download() as download:
        page.click("#report")
    path = download.value.path()
    text = Path(path).read_text()
    assert download.value.suggested_filename == "rulegate-orchard-report.md"
    assert text.startswith("# Rulegate report: the orchard rule set")
    assert "| 1 | `rm src/app.py` | DO FIRST | backup-before-delete |" in text
    assert "| 2 | `rm data/orders/oct.csv` | BLOCK | never-delete-customer-data |" in text
    assert "Before deleting anything, back it up" in text and "AGENTS.md:7" in text
    assert "```cypher" in text and "KIND_OF" in text and '$kind = "delete"' in text


def test_the_health_tab_lists_what_rulegate_misses(page):
    page.click("#tab-health")
    try:
        card = page.locator("#misses")
        assert card.is_visible() and card.locator("li").count() == 4
        assert card.locator("a").get_attribute("href").endswith("docs/design.md#limits")
    finally:
        page.click("#tab-decide")


@pytest.mark.parametrize("name", SETS)
def test_the_page_and_the_command_line_decide_every_sample_alike(page, name, tmp_path):
    """Relate compiled to WebAssembly under Pyodide, and relate-db natively: every sample of a rule set,
    run in order on a fresh graph each side, gets the same decision from the same rules."""
    from rulegate import cli, store

    page.select_option("#set", name)
    page.click("#reset")
    in_page = page.evaluate(
        "() => window.rulegate.samples().map((s) => { const r = window.rulegate.runStep(s.session, s.step);"
        " return [r.decision, r.actions.map((a) => [a.decision, a.kind, a.rules])]; })")
    folder = ROOT / "examples" / name
    scenarios = json.loads((folder / "scenarios.json").read_text())
    for item in scenarios["files"] + scenarios.get("tools", []):
        (tmp_path / item).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / item).write_text("")
    for item in scenarios.get("folders", []):
        (tmp_path / item).mkdir(parents=True, exist_ok=True)
    db = store.connect(":memory:")
    store.load_file(db, folder / "graph.json")
    native = []
    for session in scenarios["sessions"]:
        for step in session["steps"]:
            cwd = str(tmp_path / step.get("cwd", ""))
            call = ({"tool_name": "Bash", "tool_input": {"command": step["command"]}, "cwd": cwd} if step["tool"] == "Bash" else
                    {"tool_name": step["tool"], "cwd": cwd, "tool_input": {"file_path": step["path"] if step["path"].startswith(("/", "~"))
                                                                            else str(tmp_path / step["path"])}})
            worst, verdicts = cli.simulate(db, call, tmp_path, session["name"])
            native.append([worst, [[v.decision, v.action.kind, [r["id"] for r in v.decisive]] for v in verdicts]])
    assert len(in_page) == len(native) == sum(len(s["steps"]) for s in scenarios["sessions"])
    different = [(i, a, b) for i, (a, b) in enumerate(zip(in_page, native)) if a != b]
    assert not different, different[:3]
