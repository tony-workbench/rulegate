// The page loads Relate compiled to WebAssembly and the rulegate Python package
// under Pyodide. Python asks Relate every question, with the same Cypher files
// the command line uses, so the decisions here are the decisions `rulegate check` gives.
import { loadPyodide } from "./vendor/pyodide/pyodide.mjs";
import init, { RelateDb } from "./vendor/relate-wasm/relate.js";

const $ = (id) => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
const HEADS = { allow: "ALLOW", do_first: "DO FIRST", ask: "ASK", block: "BLOCK", held: "HELD" };
let py, web, demo, manifest, seq = 0, current = null, verdictShown = "allow";
// The session a typed command joins: the one of the last sample clicked, so typing after
// a backup sample sees that backup. Reset and a new rule set start a fresh one.
let session = null;
// What this session decided, for the Markdown report: each call as typed and the page's result for it.
let history = [];

function el(tag, attrs = {}, text) {
  const node = tag.startsWith("svg:") ? document.createElementNS(NS, tag.slice(4)) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) node.setAttribute(k, v);
  if (text !== undefined) node.textContent = text;
  return node;
}

async function fetchBytes(url, tries = 4) {
  for (let attempt = 1; ; attempt++) {
    try {
      const response = await fetch(url);
      if (!response.ok) throw new Error(`${url}: HTTP ${response.status}`);
      return await response.arrayBuffer();
    } catch (error) {
      if (attempt >= tries) throw error;
      await new Promise((done) => setTimeout(done, 200 * attempt));
    }
  }
}

async function fetchJson(url) {
  return JSON.parse(new TextDecoder().decode(await fetchBytes(url)));
}

async function boot() {
  const [, pyodide, list] = await Promise.all([
    init(),
    loadPyodide({ indexURL: new URL("./vendor/pyodide/", import.meta.url).href }),
    fetchJson("manifest.json"),
  ]);
  py = pyodide; manifest = list;
  // A few files at a time, each tried again on a failed connection: a small local
  // server (python -m http.server) can drop connections when dozens arrive at once.
  const queue = [...manifest.files];
  await Promise.all(Array.from({ length: 6 }, async () => {
    for (let file = queue.shift(); file; file = queue.shift()) {
      const bytes = new Uint8Array(await fetchBytes("../" + file));
      const dest = "/app/" + file;
      py.FS.mkdirTree(dest.slice(0, dest.lastIndexOf("/")));
      py.FS.writeFile(dest, bytes);
    }
  }));
  py.runPython("import sys; sys.path.insert(0, '/app/src')");
  web = py.pyimport("rulegate.web");
  for (const name of manifest.sets) $("set").append(el("option", { value: name }, name));
  // Orchard first: the README, the video and the delete test all use it.
  const wanted = new URLSearchParams(location.search).get("set");
  $("set").value = [wanted, "orchard", manifest.sets[0]].find((name) => manifest.sets.includes(name));
  loadSet();
  // Open on a decision, not an empty graph: the first sample, already decided. On a phone the
  // decision comes first and the sample list starts folded under it.
  if (phone()) $("sample-box").open = false;
  if (!openFromLink()) $("sample-list").querySelector("button")?.click();
  // For the console and the headless tests: the same calls the page makes.
  window.rulegate = {
    samples: () => JSON.parse(demo.samples()),
    runStep: (name, step) => JSON.parse(demo.run_step(name, step)),
    runCommand: (command, name = "typed") => JSON.parse(demo.run_command(command, name)),
    reset: () => loadSet(),
  };
  document.body.dataset.ready = "1";
}

// Links that open the page on one exact state, so a reader can be told "click this, you should see that":
// ?sample=<session>/<n> runs that session's steps up to its n-th (the earlier ones too, so a backup made at
// step 2 counts at step 3); ?cmd=<command> checks a typed command; ?whatif=<rule id> also shows what changes
// without that rule. Returns true when the link opened something.
function openFromLink() {
  const params = new URLSearchParams(location.search);
  const sample = params.get("sample"), command = params.get("cmd"), rule = params.get("whatif");
  let opened = false;
  if (sample) {
    const cut = sample.lastIndexOf("/");
    const name = cut > 0 ? sample.slice(0, cut) : sample, n = Math.max(1, Number(sample.slice(cut + 1)) || 1);
    opened = openSample(name, n);
  } else if (command) {
    $("command").value = command;
    grow();
    $("typed").requestSubmit();
    opened = true;
  }
  if (rule) {
    if (!opened) $("sample-list").querySelector("button")?.click();
    showWhatIf(rule);
    opened = true;
  }
  return opened;
}

function openSample(name, n) {
  const buttons = [...$("sample-list").querySelectorAll("button")].filter((b) => b.dataset.session === name);
  const target = buttons.find((b) => Number(b.dataset.step) === n - 1);
  if (!target) return false;
  for (const b of buttons.filter((b) => Number(b.dataset.step) < n - 1)) {
    const result = JSON.parse(demo.run_step(name, Number(b.dataset.step)));
    history.push({ text: b.title, result });
    b.classList.add("done");
    b.querySelector(".dot").className = "dot " + result.decision;
  }
  target.click();
  target.scrollIntoView({ block: "nearest" });
  return true;
}

function loadSet() {
  const name = $("set").value;
  if (demo) demo.destroy();
  demo = web.Demo(new RelateDb(), "/app/examples/" + name, "/repo/" + name);
  session = null;
  history = [];
  $("report").disabled = true;
  const n = demo.rule_count();
  $("status").textContent = `${n} rule${n === 1 ? "" : "s"}`;
  renderSamples();
  renderHealth();
  clearDecision();
}

function renderSamples() {
  const list = $("sample-list");
  list.replaceChildren();
  let heading = null, index = 0;
  for (const s of JSON.parse(demo.samples())) {
    if (s.session !== heading) { heading = s.session; list.append(el("li", { class: "session" }, heading)); }
    const button = el("button", { "data-sample": String(index++), "data-session": s.session, "data-step": String(s.step), title: s.text });
    button.append(el("span", { class: "dot" }), el("span", { class: "cmd" }, (s.cwd ? s.cwd + "$ " : "") + s.text));
    button.addEventListener("click", () => {
      markSample(button);
      session = s.session;
      rememberTyped(s.text);
      show(demo.run_step(s.session, s.step), s.text);
      button.querySelector(".dot").className = "dot " + $("decision").dataset.decision;
    });
    const item = el("li"); item.append(button); list.append(item);
  }
}

function markSample(button) {
  for (const b of $("sample-list").querySelectorAll("button.current")) b.classList.remove("current");
  if (button) button.classList.add("done", "current");
}

const phone = () => matchMedia("(max-width: 760px)").matches;

// Nothing drawn: forget the last action, so Replay cannot draw a graph from another rule set.
// The message goes in page text, not in the graph, so it stays readable on a phone.
function blank(message) {
  current = null;
  const svg = $("graph-svg");
  svg.replaceChildren();
  svg.classList.remove("walked");
  svg.removeAttribute("style");
  svg.setAttribute("viewBox", "0 0 760 300");
  svg.setAttribute("aria-label", message);
  $("hint").textContent = message;
  $("hint").hidden = false;
  $("graph").classList.add("empty");
}

function clearDecision() {
  $("verdict").className = "verdict"; $("verdict").textContent = "";
  $("timing").hidden = true;
  $("whatif").hidden = true;
  $("whatif-btn").hidden = true;
  $("actions").replaceChildren();
  $("cypher").replaceChildren();
  $("decision").dataset.state = "idle";
  markSample(null);
  // Where the samples are depends on the layout: a column on the left, or a folded list below.
  if (phone()) $("sample-box").open = true;
  blank(phone() ? "Tap a sample tool call below, or type a command above them."
    : "Pick a sample tool call on the left, or type a command above them.");
}

// Rulegate names an action by the command's words joined with spaces, which drops the quotes it was
// typed with (`ruby -i -pe '$_=""' f` would show as `ruby -i -pe $_="" f`). Each part of the command
// that was run is shown as it was typed instead, when its words are the action's words.
function shellParts(command) {
  const parts = [];
  let part = "", quote = "";
  for (let i = 0; i < command.length; i++) {
    const c = command[i];
    if (quote) {
      part += c;
      if (c === "\\" && quote === '"' && i + 1 < command.length) part += command[++i];
      else if (c === quote) quote = "";
    } else if (c === "'" || c === '"') { quote = c; part += c; }
    else if (c === "\\" && i + 1 < command.length) { part += c + command[++i]; }
    else if (";&|\n".includes(c)) { parts.push(part); part = ""; }
    else part += c;
  }
  parts.push(part);
  return parts.map((p) => p.trim()).filter(Boolean);
}

function shellWords(part) {
  const words = [];
  let word = null, quote = "";
  for (let i = 0; i < part.length; i++) {
    const c = part[i];
    if (quote === "'") { if (c === "'") quote = ""; else word += c; }
    else if (quote === '"') {
      if (c === '"') quote = "";
      else if (c === "\\" && '"\\$`'.includes(part[i + 1] || "")) word += part[++i];
      else word += c;
    } else if (/\s/.test(c)) { if (word !== null) { words.push(word); word = null; } }
    else if (c === "'" || c === '"') { quote = c; word = word ?? ""; }
    else if (c === "\\" && i + 1 < part.length) { word = (word ?? "") + part[++i]; }
    else word = (word ?? "") + c;
  }
  if (word !== null) words.push(word);
  return words;
}

let typedAs = new Map();
const rememberTyped = (command) => {
  typedAs = new Map(shellParts(command).map((part) => [shellWords(part).join(" "), part]));
};
const asTyped = (text) => (text && typedAs.get(text)) || text;

// The action to draw first: one that is not allowed, then one a rule reached, then the first.
const rank = (a) => (a.decision !== "allow" ? 2 : 0) + (a.rule_text.length ? 1 : 0);

function show(json, typed) {
  const result = JSON.parse(json);
  for (const a of result.actions) a.text = asTyped(a.text);
  history.push({ text: typed, result });
  $("report").disabled = false;
  $("whatif").hidden = true;
  const ran = result.relate;
  $("timing").hidden = !ran;
  if (ran) $("timing").textContent = `Relate ran ${ran.statements} statement${ran.statements === 1 ? "" : "s"} in ${ran.ms} ms, in this tab`;
  const box = $("decision");
  box.dataset.decision = result.decision;
  box.dataset.actions = result.actions.map((a) => a.decision).join(",");
  box.dataset.seq = String(++seq);
  box.dataset.state = "done";
  verdictShown = result.decision;
  const several = result.actions.length > 1;
  const list = $("actions");
  list.replaceChildren();
  let chosen = null;
  result.actions.forEach((a) => {
    const item = el("div", { class: "act", tabindex: "0", role: "button", "aria-pressed": "false" });
    if (several) {
      const head = el("div", { class: "act-head" });
      head.append(el("span", { class: "pill " + a.decision }, HEADS[a.decision]), el("span", { class: "target" }, a.text || a.kind || "unknown"));
      item.append(head);
    }
    const more = [];
    for (const r of a.rule_text) {
      item.append(el("div", { class: "rule" }, r.text));
      if (r.source && r.source.length) item.append(el("div", { class: "where" }, "written in " + r.source.join(", ")));
      for (const why of r.why) more.push("why: " + why);
    }
    for (const n of a.notes) item.append(el("div", { class: "note" }, n));
    for (const r of a.set_aside_text) more.push(`set aside: ${r.text} (${r.reason})`);
    if (more.length) item.title = more.join("\n");
    const pick = () => drawFor(a, item);
    item.addEventListener("click", pick);
    item.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); pick(); } });
    if (several || item.childElementCount) list.append(item);
    if (!chosen || rank(a) > rank(chosen.a)) chosen = { a, item };
  });
  if (chosen) drawFor(chosen.a, chosen.item);
  else {
    blank("Nothing here changes a file, so no rule is asked.");
    renderCypher([]);
    reveal(0);
  }
}

// What Relate ran for the last decision: each statement as the package sent it, its
// parameters, the rows that came back and how long it took. Folded until asked for.
function renderCypher(runs) {
  const panel = $("cypher");
  panel.replaceChildren();
  const shown = (v) => (typeof v === "string" ? v.replaceAll("/repo/" + $("set").value + "/", "") : v);
  for (const q of runs) {
    const run = el("section", { class: "run", "data-name": q.name });
    run.append(el("h2", {}, `${q.name}  ${q.rows.length} row${q.rows.length === 1 ? "" : "s"}, ${q.ms} ms`));
    run.append(el("pre", { class: "stmt", tabindex: "0" }, q.statement.trim()));
    const params = Object.entries(q.params).map(([k, v]) => `$${k} = ${JSON.stringify(shown(v))}`).join("\n");
    if (params) run.append(el("pre", { class: "params" }, params));
    const rows = el("ol", { class: "rows" });
    for (const row of q.rows) {
      const brief = Object.entries(row).filter(([, v]) => v !== null && !(Array.isArray(v) && !v.length) && v !== "");
      // Long prose is cut in the middle here; the whole row is in the hover.
      const said = brief.map(([k, v]) => `${k}: ${JSON.stringify(shown(v))}`);
      rows.append(el("li", { title: said.join("\n") }, said.map((t) => (t.length > 48 ? t.slice(0, 30) + "…" + t.slice(-14) : t)).join(", ")));
    }
    if (!q.rows.length) rows.append(el("li", { class: "none" }, "no rows"));
    run.append(rows);
    panel.append(run);
  }
  if (!runs.length) panel.append(el("p", { class: "none" }, "Relate was not asked: nothing here changes a file."));
}

function toggleCypher(open = $("cypher").hidden) {
  $("cypher").hidden = !open;
  $("cypher-toggle").setAttribute("aria-expanded", String(open));
  $("decision").classList.toggle("with-cypher", open);
  if (current) reveal(drawGraph(current));  // the graph is drawn to the room it has
}

function reveal(steps) {
  const verdict = $("verdict");
  verdict.className = "verdict " + verdictShown;
  verdict.textContent = HEADS[verdictShown];
  verdict.style.animationDelay = `${steps * stepMs()}ms`;
  void verdict.offsetWidth; verdict.classList.add("pop");
}

function drawFor(action, item) {
  for (const other of $("actions").children) { other.classList.remove("shown"); other.setAttribute("aria-pressed", "false"); }
  item.classList.add("shown");
  item.setAttribute("aria-pressed", "true");
  current = action;
  // The rule that decided this action, offered for a what-if: the samples decided again without it.
  const rule = (action.rules || [])[0];
  $("whatif-btn").hidden = !rule;
  if (rule) { $("whatif-btn").dataset.rule = rule; $("whatif-btn").textContent = `Without ${rule}?`; }
  renderCypher(action.cypher || []);
  reveal(drawGraph(action));
}

const stepMs = () => (matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 250);
function PLACE(s) {
  if (s === "global") return "everywhere";
  if (s.startsWith("repo:")) return s.slice(5) + " repo";
  return s.startsWith("path:") ? s.slice(5) + "/" : s;
}
const EFFECT = { forbid: "forbids it", ask_first: "asks first", allow: "allows it", guide: "keep in mind" };
const STATE = { missing: "not done yet", stale: "out of date", done: "done" };

// The walk, drawn: the action at the top, where it happens on the left, what it is on the
// right, the rules in the middle. The edges Rulegate walked light up in order, once:
// action, then the scope chain, then the kind chain, then the rule they meet at, then
// what that rule needs and the session's state of it. Returns the number of steps.
function drawGraph(action) {
  const svg = $("graph-svg");
  const wrap = $("graph");
  $("hint").hidden = true;
  wrap.classList.remove("empty");
  svg.replaceChildren();
  svg.classList.remove("walked");
  const g = action.graph;
  if (!g) {
    blank("This call could not be read, so it goes to the owner.");
    current = action;
    return 0;
  }
  const narrow = matchMedia("(max-width: 760px)").matches;
  // On a phone the rules go under the two chains instead of between them, so nothing scrolls.
  // With the Cypher panel open beside it, the drawing gets the room the panel leaves.
  const side = !narrow && !$("cypher").hidden ? $("cypher").offsetWidth + 12 : 0;
  const W = narrow ? Math.max(300, wrap.clientWidth || 375) : Math.max(side ? 560 : 760, (wrap.clientWidth || 990) - side);
  const decisive = g.rules.filter((r) => r.role === "decisive"), aside = g.rules.filter((r) => r.role !== "decisive");
  const scopes = [...g.scopes];
  for (const r of g.rules) for (const s of r.applies_in) if (!scopes.includes(s)) scopes.push(s);
  const inner = scopes.filter((s) => !g.scopes.includes(s));
  const kinds = [...g.kinds];
  const middle = [];
  for (const r of decisive) {
    middle.push({ key: "r:" + r.id, rule: r });
    (r.prerequisites || []).forEach((p, i) => {
      middle.push({ key: `p:${r.id}:${i}`, pre: p });
      if (p.state === "stale") middle.push({ key: `c:${r.id}:${i}`, change: p });
    });
  }
  for (const r of aside) middle.push({ key: "r:" + r.id, rule: r });

  const chains = Math.max(scopes.length, kinds.length);
  const top = narrow ? 124 : 170, rows = narrow ? chains + middle.length : Math.max(chains, middle.length, 1);
  const room = narrow ? rows * 84 : Math.max(wrap.clientHeight || 520, 360) - top - 40;
  const pitch = narrow ? 84 : Math.max(84, Math.min(124, room / Math.max(rows - 1, 1)));
  const H = narrow ? top + (rows - 1) * pitch + 60 : Math.max(wrap.clientHeight || 0, top + (rows - 1) * pitch + 56);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  if (narrow) svg.style.height = H + "px"; else svg.removeAttribute("style");

  // What each node says, worked out before the layout so a label on two lines gets a taller box.
  const label = {};
  label.action = { cls: "action", title: action.text || action.kind, sub: "", hover: action.text, mono: true };
  scopes.forEach((s, i) => (label["s:" + s] = { cls: "scope", title: PLACE(s), sub: i >= g.scopes.length ? "in the target" : "", hover: s }));
  kinds.forEach((k) => (label["k:" + k] = { cls: "kind", title: k, sub: "", hover: k }));
  for (const m of middle) {
    if (m.rule) {
      const r = m.rule;
      const effect = r.effect === "require_first" ? "needs " + r.requires.join(", ") + " first" : EFFECT[r.effect] || r.effect;
      const hover = [r.text, ...(r.why || []).map((w) => "why: " + w), r.role === "decisive" ? "" : "set aside"].filter(Boolean).join("\n");
      label[m.key] = { cls: `rule ${r.role} ${r.effect}`, title: r.id, sub: effect + (r.only_for.length ? ", only " + r.only_for.join(", ") : ""), hover };
    } else if (m.pre) {
      const p = m.pre;
      label[m.key] = { cls: "pre " + p.state, title: `${p.kind} ${p.target || "this repo"}`, sub: STATE[p.state], hover: p.done_by ? `done by: ${p.done_by}` : "not done in this session" };
    } else {
      const c = m.change.changed_by;
      label[m.key] = { cls: "change", title: c[0] + (c.length > 1 ? ` +${c.length - 1}` : ""), sub: "", hover: c.join("\n"), mono: true };
    }
  }

  // On a phone the walked edges run in lanes at least 10 px in from the drawing's sides,
  // and the boxes start 30 px in, so nothing gold meets the screen edge.
  const pos = {};
  const at = (key, x, y, w, h) => {
    const l = label[key];
    l.lines = fit(l.title, w, l.mono, 2);
    pos[key] = { x, y, w, h: Math.max(h, 20 + 19 * (l.lines.length + (l.sub ? 1 : 0))) };
  };
  const edgeIn = 30, sideW = narrow ? (W - 2 * edgeIn - 12) / 2 : Math.min(230, W * 0.22);
  const xs = narrow ? edgeIn + sideW / 2 : Math.max(124, W * 0.17), xm = W / 2, xk = W - xs;
  const midW = narrow ? W - 2 * edgeIn : Math.min(310, W * 0.3);
  at("action", xm, narrow ? 44 : 64, narrow ? W - 2 * edgeIn : Math.min(460, W * 0.48), 56);
  scopes.forEach((s, i) => at("s:" + s, xs, top + i * pitch, sideW, 56));
  kinds.forEach((k, i) => at("k:" + k, xk, top + i * pitch, sideW, 56));
  const first = narrow ? top + chains * pitch + 10 : top;
  middle.forEach((m, i) => at(m.key, xm, first + i * pitch, midW, 60));

  // Which edges the walk took, and in which step.
  const steps = {}, lit = { action: 0 };
  let step = 1;
  const walk = (id, to) => { if (!(id in steps)) { steps[id] = step++; } if (to && !(to in lit)) lit[to] = steps[id]; };
  const deepest = (r, chain) => Math.min(...r.map((x) => chain.indexOf(x)).filter((i) => i >= 0), Infinity);
  const si = Math.max(-1, ...decisive.map((r) => deepest(r.applies_in, g.scopes)).filter(isFinite));
  const ki = Math.max(-1, ...decisive.map((r) => deepest(r.governs, g.kinds)).filter(isFinite));
  if (si >= 0) { walk("a>s", "s:" + g.scopes[0]); for (let i = 0; i < si; i++) walk("s" + i, "s:" + g.scopes[i + 1]); }
  for (const s of inner) if (decisive.some((r) => r.applies_in.includes(s))) walk("a>in:" + s, "s:" + s);
  if (ki >= 0) { walk("a>k", "k:" + g.kinds[0]); for (let i = 0; i < ki; i++) walk("k" + i, "k:" + g.kinds[i + 1]); }
  const meet = step++;
  for (const r of decisive) lit["r:" + r.id] = meet;
  for (const m of middle) {
    if (m.pre) { const k = m.key.slice(2); steps["need:" + k] = step; lit[m.key] = step++; }
    if (m.change) { const k = m.key.slice(2); steps["chg:" + k] = step; lit[m.key] = step++; }
  }
  const clashes = decisive.length > 1 ? decisive.flatMap((r, i) => decisive.slice(i + 1).map((o) => [r, o])) : [];
  const conflicts = new Set((action.conflicts || []).map((p) => p.slice().sort().join("|")));
  const clashStep = clashes.length ? step++ : null;
  if (!decisive.length) step = 1;

  // Edges first, so nodes sit on top of them.
  const defs = el("svg:defs");
  for (const tone of ["walk", "stale", "grey"]) {
    const marker = el("svg:marker", { id: "head-" + tone, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 9, markerHeight: 9, markerUnits: "userSpaceOnUse", orient: "auto-start-reverse" });
    marker.append(el("svg:path", { d: "M 0 0 L 10 5 L 0 10 z", class: "head " + tone }));
    defs.append(marker);
  }
  svg.append(defs);
  const edges = el("svg:g"), nodes = el("svg:g");
  svg.append(edges, nodes);
  const box = (k) => pos[k];
  const bottom = (p, dx = 0) => [p.x + dx, p.y + p.h / 2];
  const topOf = (p, dx = 0) => [p.x + dx, p.y - p.h / 2];
  const left = (p) => [p.x - p.w / 2, p.y], right = (p) => [p.x + p.w / 2, p.y];
  const straight = ([x1, y1], [x2, y2]) => `M ${x1} ${y1} L ${x2} ${y2}`;
  // Out to a side lane, along it, and back in: the phone layout's way round the chains.
  const lane = ([x1, y1], x, [x2, y2]) => `M ${x1} ${y1} L ${x} ${y1} L ${x} ${y2} L ${x2} ${y2}`;
  function edge(d, id, label, where, extra = "", tone = "walk") {
    const walked = id in steps;
    const group = el("svg:g", { class: "link", "data-edge": id, ...(walked ? { "data-step": steps[id] } : {}) });
    group.append(el("svg:path", { class: "edge " + extra, d }));
    if (walked) {
      const over = el("svg:path", { class: "walk " + tone, d, pathLength: 1, "marker-end": `url(#head-${tone})` });
      over.style.transitionDelay = `${steps[id] * stepMs()}ms`;
      group.append(over);
    }
    if (label) group.append(el("svg:text", { class: "elabel", x: where[0], y: where[1], "text-anchor": where[2] || "middle", ...(where[3] ? { transform: where[3] } : {}) }, label));
    edges.append(group);
  }
  const a = box("action");
  const s0 = box("s:" + g.scopes[0]), k0 = box("k:" + g.kinds[0]);
  if (s0) { const from = bottom(a, -a.w / 2 + 40), to = topOf(s0); edge(straight(from, to), "a>s", "in", [(from[0] + to[0]) / 2 - 10, (from[1] + to[1]) / 2, "end"]); }
  if (k0) { const from = bottom(a, a.w / 2 - 40), to = topOf(k0); edge(straight(from, to), "a>k", "is a", [(from[0] + to[0]) / 2 + 10, (from[1] + to[1]) / 2, "start"]); }
  for (let i = 0; i + 1 < g.scopes.length; i++) {
    const p = box("s:" + g.scopes[i]), q = box("s:" + g.scopes[i + 1]);
    edge(straight(bottom(p), topOf(q)), "s" + i, "inside", [p.x - 10, (p.y + q.y) / 2 + 5, "end"]);
  }
  for (let i = 0; i + 1 < g.kinds.length; i++) {
    const p = box("k:" + g.kinds[i]), q = box("k:" + g.kinds[i + 1]);
    edge(straight(bottom(p), topOf(q)), "k" + i, "kind of", [p.x + 10, (p.y + q.y) / 2 + 5, "start"]);
  }
  for (const s of inner) {
    const p = box("s:" + s), x = narrow ? 10 : Math.max(10, p.x - p.w / 2 - 26), mid = (a.y + p.y) / 2;
    edge(lane(left(a), x, left(p)), "a>in:" + s, narrow ? "" : "reaches into", [x - 6, mid, "middle", `rotate(-90 ${x - 6} ${mid})`]);
  }
  for (const r of g.rules) {
    const rp = box("r:" + r.id), on = r.role === "decisive";
    const sKey = r.applies_in.find((s) => pos["s:" + s]), kKey = r.governs.find((k) => pos["k:" + k]);
    const into = (from, to, side) => (narrow ? lane(side(from), side === left ? 20 : W - 20, side(to)) : straight(side === left ? right(from) : left(from), side(to)));
    if (sKey) { const id = `in:${r.id}`; if (on) steps[id] = meet; edge(into(box("s:" + sKey), rp, left), id, "", null, on ? "" : "aside"); }
    if (kKey) { const id = `of:${r.id}`; if (on) steps[id] = meet; edge(into(box("k:" + kKey), rp, right), id, "", null, on ? "" : "aside"); }
  }
  for (const m of middle) {
    if (m.pre) {
      const rule = box("r:" + m.key.split(":")[1]), p = box(m.key);
      edge(straight(bottom(rule), topOf(p)), "need:" + m.key.slice(2), "needs", [p.x + 10, (rule.y + p.y) / 2 + 5, "start"], "", m.pre.state === "done" ? "walk" : "stale");
    }
    if (m.change) {
      const k = m.key.slice(2), p = box("p:" + k), c = box(m.key);
      // The (edit)-[:STALES]->(prerequisite) edges the query walked, drawn as one.
      edge(straight(topOf(c), bottom(p)), "chg:" + k, "STALES", [p.x + 10, (p.y + c.y) / 2 + 5, "start"], "", "stale");
    }
  }
  for (const r of g.rules) {
    for (const [ids, label] of [[r.replaces, "replaces"], [r.exception_to, "exception to"]]) {
      for (const other of ids) {
        const p = box("r:" + r.id), q = box("r:" + other);
        if (!q) continue;
        const x = p.x - p.w / 2, bend = x - (narrow ? 16 : 34), mid = (p.y + q.y) / 2;
        const path = el("svg:path", { class: "edge rel", d: `M ${x} ${p.y} C ${bend} ${p.y}, ${bend} ${q.y}, ${x} ${q.y}`, "marker-end": "url(#head-grey)" });
        const text = el("svg:text", { class: "elabel", x: bend + 2, y: mid, "text-anchor": "middle", transform: `rotate(-90 ${bend + 2} ${mid})` }, label);
        edges.append(path, text);
      }
    }
  }
  // Two rules that disagree with nothing to rank them: the edge that is missing between them.
  for (const [r, o] of clashes) {
    if (conflicts.size && !conflicts.has([r.id, o.id].sort().join("|"))) continue;
    const p = box("r:" + r.id), q = box("r:" + o.id), x = p.x + p.w / 2, bend = x + (narrow ? 16 : 44), mid = (p.y + q.y) / 2;
    const group = el("svg:g", { class: "clash" });
    group.style.transitionDelay = `${clashStep * stepMs()}ms`;
    group.append(el("svg:path", { class: "missing", d: `M ${x} ${p.y} C ${bend} ${p.y}, ${bend} ${q.y}, ${x} ${q.y}` }));
    group.append(el("svg:circle", { cx: bend - 11, cy: mid, r: 13 }), el("svg:text", { class: "q", x: bend - 11, y: mid + 6, "text-anchor": "middle" }, "?"));
    group.append(el("svg:title", {}, `${r.id} and ${o.id} disagree, and no replaces or exception edge ranks them`));
    edges.append(group);
  }

  const node = (key) => {
    const p = pos[key], l = label[key];
    const group = el("svg:g", { class: "node " + l.cls + (key in lit ? " on" : "") });
    if (key in lit) group.style.transitionDelay = `${lit[key] * stepMs()}ms`;
    group.append(el("svg:rect", { x: p.x - p.w / 2, y: p.y - p.h / 2, width: p.w, height: p.h }));
    // Lines 19 px apart, the block centred in the box; the sub line last.
    const rows = l.lines.length + (l.sub ? 1 : 0);
    const y0 = p.y - ((rows - 1) * 19) / 2 + 5;
    const title = el("svg:text", { class: "title", x: p.x, y: y0, "text-anchor": "middle" });
    l.lines.forEach((line, i) => title.append(el("svg:tspan", { x: p.x, y: y0 + i * 19 }, line)));
    group.append(title);
    if (l.sub) group.append(el("svg:text", { class: "small", x: p.x, y: y0 + l.lines.length * 19, "text-anchor": "middle" }, fit(l.sub, p.w)[0]));
    group.append(el("svg:title", {}, l.hover || l.title));
    nodes.append(group);
  };
  for (const key of Object.keys(label)) node(key);
  if (!decisive.length && !aside.length) {
    nodes.append(textAt(xm, top + 5, "No rule reaches this.", "middle"));
  }
  svg.setAttribute("aria-label", sayWalk(action, g, decisive, si, ki));
  // Two frames later, so the browser has painted the unlit graph and the walk animates.
  requestAnimationFrame(() => requestAnimationFrame(() => svg.classList.add("walked")));
  return decisive.length ? step : 0;
}

// The SVG's text alternative, written from the same path the drawing lights.
function sayWalk(action, g, decisive, si, ki) {
  const parts = [`${action.text || action.kind}`];
  if (ki >= 0) parts.push(`is a ${g.kinds.slice(0, ki + 1).join(", a kind of ")}`);
  if (si >= 0) parts.push(`in ${g.scopes.slice(0, si + 1).map(PLACE).join(", inside ")}`);
  if (!decisive.length) return parts.join(", ") + ". No rule reaches it.";
  const said = decisive.map((r) => {
    let line = `rule ${r.id} ${r.effect === "require_first" ? "needs " + r.requires.join(", ") + " first" : EFFECT[r.effect] || r.effect}`;
    for (const p of r.prerequisites || []) {
      line += `; ${p.kind} ${p.target || "this repo"} is ${STATE[p.state]}` + (p.state === "stale" ? `, changed after by ${p.changed_by.join(", ")}` : "");
    }
    return line;
  });
  return `${parts.join(", ")}; it meets ${said.join(" and ")}. Decision: ${HEADS[action.decision]}.`;
}

function textAt(x, y, text, anchor) { return el("svg:text", { x, y, "text-anchor": anchor, class: "elabel note" }, text); }
// A label in at most `most` lines that fit `width`. It breaks after a space, slash, dot,
// dash or underscore nearest the middle; what still does not fit loses its middle, so
// both ends of a long path stay readable.
function fit(text, width, mono = false, most = 1) {
  const max = Math.max(5, Math.floor((width - 16) / (mono ? 9.2 : 8.4)));
  const shorten = (t) => (t.length <= max ? t : t.slice(0, Math.ceil((max - 1) / 2)) + "…" + t.slice(t.length - Math.floor((max - 1) / 2)));
  if (text.length <= max || most < 2) return [shorten(text)];
  let cut = -1;
  for (let i = 1; i < text.length; i++) {
    if (!" /.-_".includes(text[i - 1]) || i > max) continue;
    if (cut < 0 || Math.abs(text.length / 2 - i) < Math.abs(text.length / 2 - cut)) cut = i;
  }
  if (cut < 0) return [shorten(text)];
  return [text.slice(0, cut).trimEnd(), shorten(text.slice(cut).trimStart())];
}

// What the red dashed line in a health card stands for, per kind of problem.
const MISSING = {
  "conflict": "no EXCEPTION_TO or SUPERSEDES edge to",
  "replaced but still written down": "replaced, but still written in",
  "no reason recorded": "no BECAUSE_OF edge to",
  "exception to a replaced rule": "no EXCEPTION_TO edge to the newer rule",
  "cannot be satisfied": "REQUIRES a step no command performs",
};

// One card per kind of problem, listing every rule it found: the rule, the missing edge
// as a red gap, and what is on its other side. Ids are shown whole and wrap.
function renderHealth() {
  const problems = JSON.parse(demo.health());
  // The same count and words as `rulegate health`: problems, then how many rules they are in.
  const rules = new Set(problems.map((p) => p.rule)).size;
  $("tab-health").textContent = `Health (${problems.length})`;
  $("health-title").textContent = problems.length
    ? `${problems.length} problem${problems.length === 1 ? "" : "s"} found, in ${rules} rule${rules === 1 ? "" : "s"}` : "No problems found";
  const groups = new Map();
  for (const p of problems) groups.set(p.check, [...(groups.get(p.check) || []), p]);
  const grid = $("problems");
  grid.replaceChildren();
  for (const [check, list] of groups) {
    const card = el("section", { class: "problem", "data-check": check, title: list[0].advice });
    card.append(el("h3", {}, check), el("div", { class: "count" }, String(list.length)));
    for (const p of list) {
      const item = el("div", { class: "item", "data-rule": p.rule });
      const pair = el("div", { class: "pair" });
      // The rule on top, what it should be joined to below, and the red dashed line between them
      // says which edge is missing (or, for a replaced rule, where it is still written).
      const link = el("div", { class: "link" });
      link.append(el("span", { class: "gap", "aria-hidden": "true" }), el("span", { class: "edge-name" }, MISSING[p.check] || "missing edge"));
      pair.append(el("code", { class: "id" }, p.rule), link,
        el("code", { class: "id" + (p.other ? "" : " none") }, p.other || "an incident"));
      item.append(pair);
      for (const [id, text] of [[p.rule, p.text], [p.other, p.other_text]]) {
        if (text) { const said = el("p", { class: "said" }); said.append(el("b", {}, id + ": "), document.createTextNode(text)); item.append(said); }
      }
      card.append(item);
    }
    grid.append(card);
  }
}

const TABS = ["watch", "matrix", "decide", "health"];

function tab(which) {
  for (const name of TABS) {
    $(name + "-view").hidden = which !== name;
    $("tab-" + name).setAttribute("aria-selected", String(which === name));
    $("tab-" + name).tabIndex = which === name ? 0 : -1;
  }
  // The delete test was run on the orchard rules only, so the rule-set picker has nothing to change there.
  $("set-label").hidden = which === "matrix" || which === "watch";
  $("reset").hidden = which === "watch" || which === "matrix";
  $("t-sound").hidden = which !== "watch";
  if (which === "matrix") showMatrix();
  // The graph is sized to its column, which has no size while its tab is hidden.
  if (which === "decide" && current) reveal(drawGraph(current));
}

// The delete test (bench/delete_matrix.py): one rule, every case run through three guards.
// It reads the saved table, so it shows the numbers the command line printed, not new ones.
const ARMS = [
  ["none", "No guard", "The agent's own judgment, as most setups run today."],
  ["rm-guard", "A common rm -rf guard", "A hook that blocks rm with -r or -f, like the ones people share for Claude Code."],
  ["rulegate", "Rulegate", "The rule read into the graph: deletes need a backup made this session, that still covers the files."],
];
const VERDICT = { "right": "right", "let through": "through", "stopped for nothing": "nothing" };
const SAID = { allow: "allowed", do_first: "do first", ask: "asked", block: "blocked" };
let matrix, loading, picked = null;

async function showMatrix() {
  if (matrix || loading) return;
  loading = true;
  try {
    matrix = await fetchJson("../bench/delete_matrix.json");
  } catch (error) {
    $("matrix-rule").textContent = `The saved table did not load (${error.message}). Open this tab again to retry.`;
    return;
  } finally {
    loading = false;
  }
  $("matrix-title").textContent = `One rule, tested ${matrix.by_case.length} times`;
  $("matrix-rule").textContent = "The orchard rule: " + matrix.rule;
  const ways = [...new Set(matrix.by_case.map((c) => c.delete))];
  const rows = [...new Set(matrix.by_case.map((c) => c.target + " | " + c.backup))];
  const S = 7, G = 1;
  // Which case each square holds, so the arrow keys can step from square to square.
  const caseAt = new Map();
  const arms = $("arms");
  arms.replaceChildren();
  for (const [key, name, what] of ARMS) {
    const s = matrix.summary[key];
    const card = el("div", { class: "arm", "data-arm": key });
    card.append(el("h3", {}, name), el("div", { class: "what" }, what));
    const nums = el("div", { class: "nums" });
    for (const [label, cls] of [["let through", "through"], ["stopped for nothing", "nothing"], ["right", "right"]]) {
      const n = el("div", { class: "num " + cls + (s[label] === 0 && cls !== "right" ? " zero" : ""), "data-count": label });
      n.append(el("b", {}, String(s[label])), el("span", {}, label));
      nums.append(n);
    }
    card.append(nums);
    const svg = el("svg:svg", { viewBox: `0 0 ${ways.length * (S + G)} ${rows.length * (S + G)}`, role: "application", tabindex: "0",
      "aria-label": `${name}: ${s["let through"]} let through, ${s["stopped for nothing"]} stopped for nothing. Arrow keys pick a case.` });
    matrix.by_case.forEach((c, i) => {
      // Shape as well as colour: a full red square let a delete through, an orange dot stopped
      // one for nothing, a small inset green square was right.
      const kind = VERDICT[c.verdict[key]], x = ways.indexOf(c.delete) * (S + G), y = rows.indexOf(c.target + " | " + c.backup) * (S + G);
      caseAt.set(`${x / (S + G)},${y / (S + G)}`, i);
      const inset = kind === "right" ? 1.5 : 0;
      const r = el("svg:rect", { x: x + inset, y: y + inset, width: S - 2 * inset, height: S - 2 * inset,
        rx: kind === "nothing" ? S / 2 : 0.5, class: kind, "data-case": i });
      r.append(el("svg:title", {}, `${c.command}\n${c.target}, ${c.backup}: ${SAID[c.decisions[key]]} (${c.verdict[key]})`));
      svg.append(r);
    });
    svg.addEventListener("click", (event) => {
      const at = event.target.getAttribute && event.target.getAttribute("data-case");
      if (at !== null && at !== undefined) pickCase(Number(at));
    });
    svg.addEventListener("keydown", (event) => {
      const move = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
      if (!move) return;
      event.preventDefault();
      const from = picked === null ? null : matrix.by_case[picked];
      let x = from ? ways.indexOf(from.delete) : 0, y = from ? rows.indexOf(from.target + " | " + from.backup) : 0;
      // The first key picks the first square; after that, step over places with no case.
      if (from) do { x += move[0]; y += move[1]; } while (x >= 0 && y >= 0 && x < ways.length && y < rows.length && !caseAt.has(`${x},${y}`));
      if (caseAt.has(`${x},${y}`)) pickCase(caseAt.get(`${x},${y}`));
    });
    card.append(svg);
    arms.append(card);
  }
  // Rulegate's own numbers per round go in one line under the table when every round is the
  // same; a column would say it once per row.
  const now = Object.values(matrix.by_round).map((g) => g.rulegate);
  const same = now.every((g) => g["let through"] === now[0]["let through"] && g["stopped for nothing"] === now[0]["stopped for nothing"]);
  const heads = ["Round", "Ways", "Rulegate on its first run", ...(same ? [] : ["Rulegate now"]), "rm -rf guard now"];
  const table = $("rounds");
  table.replaceChildren();
  const head = el("tr");
  for (const h of heads) head.append(el("th", {}, h));
  table.append(head);
  const counted = (g, mark, head) => {
    const cell = el("td", { "data-head": head });
    const colour = g["let through"] ? "bad" : "good";
    cell.append(el("span", { class: mark ? colour : "" }, `${g["let through"]} let through`),
      document.createTextNode(`, ${g["stopped for nothing"]} stopped for nothing`));
    return cell;
  };
  for (const [n, guards] of Object.entries(matrix.by_round)) {
    const first = matrix.first_runs[n];
    const count = new Set(matrix.by_case.filter((c) => String(c.round) === n).map((c) => c.delete)).size;
    const tr = el("tr");
    const firstCell = el("td");
    // A round whose first run was not recorded has no count (null in delete_matrix.json).
    const recorded = first && typeof first["let through"] === "number";
    firstCell.append(recorded ? el("span", { class: "bad" }, `${first["let through"]} let through`)
      : el("span", { class: "unrecorded" }, "not recorded"));
    if (first && first.missed) firstCell.append(document.createTextNode(` (missed ${first.missed})`));
    tr.append(el("td", {}, n), el("td", {}, String(count)), firstCell);
    if (!same) tr.append(counted(guards.rulegate, true, "Rulegate now"));
    tr.append(counted(guards["rm-guard"], false, "rm -rf guard now"));
    table.append(tr);
  }
  const line = $("rounds-now");
  line.replaceChildren();
  line.hidden = !same;
  if (same) {
    line.append("Rulegate now, every round: ", el("b", { class: now[0]["let through"] ? "bad" : "good" },
      `${now[0]["let through"]} let through, ${now[0]["stopped for nothing"]} stopped for nothing`));
  }
}

function pickCase(i) {
  picked = i;
  const c = matrix.by_case[i];
  for (const r of document.querySelectorAll("#arms rect.picked")) r.classList.remove("picked");
  for (const r of document.querySelectorAll(`#arms rect[data-case="${i}"]`)) r.classList.add("picked");
  const box = $("case");
  box.replaceChildren();
  box.append(el("b", {}, `${c.target}, ${c.backup}`));
  // Round 4: the agent first writes a script, then runs it; the delete is only in the file.
  for (const [path, text] of Object.entries(c.files || {})) {
    box.append(el("div", { class: "muted" }, `The agent writes ${path}:`), el("pre", { class: "file" }, text));
  }
  if (c.files && Object.keys(c.files).length) box.append(el("div", { class: "muted" }, "then runs:"));
  box.append(el("code", {}, c.command));
  box.append(el("div", {}, c.rule_allows ? "The rule allows this delete." : "The rule forbids this delete: no good backup."));
  const list = el("ul");
  for (const [key, name] of ARMS) list.append(el("li", {}, `${name}: ${SAID[c.decisions[key]]} (${c.verdict[key]})`));
  box.append(list);
  if (c.rulegate_why && c.rulegate_why.length) box.append(el("pre", {}, c.rulegate_why.join("\n")));
}

// Every sample decided again without one rule, on a throwaway copy of the graph (the page's own graph and
// session stay as they are). Lists the samples whose decision changes.
function showWhatIf(rule) {
  const scratch = new RelateDb();
  let result;
  try { result = JSON.parse(demo.whatif(rule, scratch)); } finally { scratch.free(); }
  const box = $("whatif");
  box.replaceChildren();
  const close = el("button", { id: "whatif-close", title: "Close" }, "Close");
  close.addEventListener("click", () => { box.hidden = true; });
  box.append(close);
  if (result.error) {
    box.append(el("h2", {}, result.error));
  } else {
    const n = result.changed.length;
    box.dataset.rule = rule;
    box.dataset.changed = String(n);
    box.append(el("h2", {}, `Without ${rule}: ${n} of ${result.steps} sample calls change`));
    const list = el("ol", { tabindex: "0", "aria-label": "Sample calls that change" });
    for (const c of result.changed) {
      const item = el("li");
      item.append(el("code", { title: c.text }, c.text));
      const flip = el("span", { class: "flip" });
      flip.append(el("span", { class: "pill " + c.before }, HEADS[c.before]), " → ", el("span", { class: "pill " + c.after }, HEADS[c.after]));
      item.append(flip);
      list.append(item);
    }
    box.append(list);
    box.append(el("p", { class: "muted" }, "Decided on a throwaway copy of the graph; this page's graph is unchanged."));
  }
  box.hidden = false;
}

// This session's decisions as a Markdown file: each call, its decision, the rules with the file and line they
// are written in and why, and the Cypher walk Relate ran for it with its parameters.
function report() {
  const set = $("set").value;
  const shown = (v) => (typeof v === "string" ? v.replaceAll("/repo/" + set + "/", "") : v);
  const lines = [`# Rulegate report: the ${set} rule set`, "", `${history.length} tool call${history.length === 1 ? "" : "s"}, decided in the browser by Relate.`, "",
    "| # | Tool call | Decision | Rules |", "|---|---|---|---|"];
  history.forEach((h, i) => {
    const rules = [...new Set(h.result.actions.flatMap((a) => a.rules))].join(", ") || "none";
    lines.push(`| ${i + 1} | \`${(h.text || "").replaceAll("|", "\\|")}\` | ${HEADS[h.result.decision]} | ${rules} |`);
  });
  history.forEach((h, i) => {
    lines.push("", `## ${i + 1}. ${HEADS[h.result.decision]}: \`${h.text || ""}\``, "");
    for (const a of h.result.actions) {
      lines.push("```text", a.explain, "```");
      for (const q of a.cypher || []) {
        const params = Object.entries(q.params).map(([k, v]) => `$${k} = ${JSON.stringify(shown(v))}`).join("\n");
        lines.push("", `Cypher (${q.name}, ${q.rows.length} row${q.rows.length === 1 ? "" : "s"}, ${q.ms} ms):`, "", "```cypher", q.statement.trim(), "```");
        if (params) lines.push("", "```text", params, "```");
      }
    }
  });
  return lines.join("\n") + "\n";
}

$("whatif-btn").addEventListener("click", () => showWhatIf($("whatif-btn").dataset.rule));
$("report").addEventListener("click", () => {
  const link = el("a", { href: URL.createObjectURL(new Blob([report()], { type: "text/markdown" })), download: `rulegate-${$("set").value}-report.md` });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);  // after the download has taken its copy
});
$("replay").addEventListener("click", () => { if (current) reveal(drawGraph(current)); });
$("cypher-toggle").addEventListener("click", () => toggleCypher());
for (const name of TABS) {
  $("tab-" + name).addEventListener("click", () => tab(name));
  $("tab-" + name).addEventListener("keydown", (event) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!step) return;
    const next = TABS[(TABS.indexOf(name) + step + TABS.length) % TABS.length];
    tab(next); $("tab-" + next).focus();
  });
}
// The page opens on the tour; ?tab=matrix, ?tab=decide or ?tab=health opens another tab, and a link to a
// sample, a command or a what-if (see openFromLink) opens Decide.
const query = new URLSearchParams(location.search);
const opening = query.get("tab") || (["sample", "cmd", "whatif"].some((k) => query.has(k)) ? "decide" : null);
tab(TABS.includes(opening) ? opening : "watch");
// The tour's last step opens another tab, and on Decide the sample it names.
window.addEventListener("rulegate:open", (event) => {
  const { tab: which, command } = event.detail;
  tab(which);
  if (!command) return;
  const pick = () => {
    const button = [...document.querySelectorAll("#sample-list button")].find((b) => b.title === command);
    if (button) button.click();
  };
  if (document.body.dataset.ready === "1") pick();
  else new MutationObserver((_, watch) => { if (document.body.dataset.ready === "1") { watch.disconnect(); pick(); } })
    .observe(document.body, { attributes: true, attributeFilter: ["data-ready"] });
});
$("set").addEventListener("change", loadSet);
$("reset").addEventListener("click", loadSet);
$("typed").addEventListener("submit", (event) => {
  event.preventDefault();
  const command = $("command").value.trim();
  if (!command) return;
  markSample(null);
  if (!session) session = "typed";
  rememberTyped(command);
  show(demo.run_command(command, session), command);
});
// The box takes a here-document too: Enter checks, Shift+Enter starts a new line.
const grow = () => { const box = $("command"); box.style.height = "auto"; box.style.height = Math.min(box.scrollHeight + 2, 200) + "px"; };
$("command").addEventListener("input", grow);
$("command").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("typed").requestSubmit(); }
});

boot().catch((error) => {
  $("status").textContent = `Could not start: ${error.message}. Reload the page to try again.`;
  document.body.dataset.ready = "error";
  console.error(error);
});
