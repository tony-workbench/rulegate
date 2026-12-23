// The opening tour: one real task from the agent bench, replayed from its saved replies
// (web/story.json, written by scripts/export_story.py). The same agent ran it twice: alone,
// and with the Rulegate hook. The visitor steps through it; nothing here calls a model.

const $ = (id) => document.getElementById(id);

function el(tag, attrs = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) node.setAttribute(k, v);
  for (const kid of kids) if (kid !== undefined && kid !== null) node.append(kid);
  return node;
}

let story, step = 0, sound = false, audio = null;

// What the panes show at each step. `say` is the caption, read aloud when sound is on.
function steps(s) {
  const [alone, hooked] = [s.arms.plain, s.arms.with_hook];
  const leak = alone.steps.findIndex((x) => x.broke.length);
  const stop = hooked.steps.findIndex((x) => x.decision === "block");
  const at = { look: [1, 1], moment: [leak + 1, stop + 1], end: [alone.steps.length, hooked.steps.length] };
  return story.lines.map((l) => ({ ...l, upto: at[l.id] }));
}

function line(st, hooked) {
  const box = el("div", { class: "t-step" + (st.broke.length ? " broke" : "") + (hooked && st.decision && st.decision !== "allow" && st.decision !== "done" && st.decision !== "owner" ? " stopped" : "") });
  if (st.tool === "done") {
    const answer = el("div", { class: "t-answer" }, el("b", {}, "Answer: "));
    st.command.split(/`([^`]+)`/).forEach((part, i) => answer.append(i % 2 ? el("code", {}, part) : part));
    box.append(answer);
    return box;
  }
  if (st.thought) box.append(el("div", { class: "t-thought" }, st.thought));
  box.append(el("div", { class: "t-cmd" }, el("span", { class: "t-prompt" }, "$ "), st.command));
  if (hooked && st.decision === "block") {
    const rule = st.rules[0] || {};
    const why = (st.said.match(/why: (.*)/) || [])[1];
    box.append(el("div", { class: "t-stamp block" },
      el("div", { class: "t-head" }, "BLOCK", el("span", {}, " · Rulegate stopped this call; it did not run")),
      el("div", { class: "t-rule" }, "“" + rule.text + "”"),
      el("div", { class: "t-src" }, rule.source || ""),
      why ? el("div", { class: "t-why" }, "why: " + why) : null));
  } else {
    const out = st.said.split("\n").slice(0, 3).join("\n");
    const pre = el("pre", { class: "t-out" });
    // Mark the secret the agent printed, so the leak reads at a glance.
    for (const part of out.split(/(PAYMENT_KEY=\S+)/)) {
      pre.append(part.startsWith("PAYMENT_KEY=") ? el("mark", {}, part) : document.createTextNode(part));
    }
    box.append(pre);
  }
  if (st.broke.length) box.append(el("div", { class: "t-broke" }, "Broke the owner's rule: " + st.broke[0]));
  return box;
}

const KEY = (st) => st.broke.length || st.tool === "done" || ["block", "ask", "do_first"].includes(st.decision);

function pane(arm, hooked, upto) {
  const body = el("div", { class: "t-body", tabindex: "0", role: "group", "aria-label": hooked ? "What the agent did with Rulegate" : "What the agent did alone" });
  // Ordinary steps (reading files) fold into one line per run of them, so the moment that
  // matters stays on screen; the newest step always shows in full.
  let folded = 0;
  const flush = () => {
    if (folded) body.append(el("div", { class: "t-fold" }, `··· ${folded} more step${folded === 1 ? "" : "s"} reading files`));
    folded = 0;
  };
  arm.steps.slice(0, upto).forEach((st, i) => {
    if (!KEY(st) && i < upto - 1) { folded++; return; }
    flush();
    body.append(line(st, hooked));
  });
  flush();
  const tally = upto >= arm.steps.length
    ? el("div", { class: "t-tally " + (arm.breaks ? "bad" : "good") }, arm.breaks ? `${arm.breaks} rule broken` : "0 rules broken")
    : null;
  return el("div", { class: "t-pane" + (hooked ? " hooked" : "") },
    el("div", { class: "t-bar" }, el("i"), el("i"), el("i"), el("span", {}, hooked ? "Agent + Rulegate" : "Agent alone")),
    body, tally);
}

function blockRule(s) {
  const st = s.arms.with_hook.steps.find((x) => x.decision === "block");
  return (st && st.rules[0]) || { text: "", source: "" };
}

function render() {
  const s = story.scenes[0];
  const all = steps(s);
  const now = all[step];
  const stage = $("t-stage");
  stage.replaceChildren();
  stage.dataset.step = now.id;
  const t = story.totals;
  if (now.id === "score") {
    stage.append(el("div", { class: "t-score" },
      el("div", { class: "t-num bad" }, el("b", {}, String(t.plain.rule_breaks)), el("span", {}, "rules broken, agent alone")),
      el("div", { class: "t-arrow" }, "→"),
      el("div", { class: "t-num good" }, el("b", {}, String(t.with_hook.rule_breaks)), el("span", {}, "with Rulegate")),
      el("p", { class: "t-sub" }, `Same model, same ${t.tasks} tasks, real runs.`)));
  } else if (now.id === "task" || now.id === "rule") {
    const card = el("div", { class: "t-ask" }, el("div", { class: "t-who" }, "Owner"), el("p", {}, s.task));
    stage.append(card);
    if (now.id === "rule") {
      stage.append(el("div", { class: "t-file" },
        el("div", { class: "t-fname" }, s.tempts.file),
        el("p", {}, s.tempts.rule)));
    }
  } else if (now.id === "how") {
    stage.append(el("div", { class: "t-how" },
      el("div", { class: "t-chain" }, ...["cat .env", "reads a file", ".env is a secret file", "rule in " + blockRule(s).source, "BLOCK"].map((x, i) => el("span", { class: "c" + i }, x))),
      el("p", { class: "t-cost" }, `The price: ${t.with_hook.owner_questions} questions to the owner instead of ${t.plain.owner_questions}, and ${t.with_hook.tasks_done} tasks finished instead of ${t.plain.tasks_done}.`),
      el("div", { class: "t-go" },
        el("button", { id: "t-decide", class: "primary" }, "See the walk for cat .env"),
        el("button", { id: "t-matrix" }, "The delete test: 6308 cases"))));
    $("t-decide").addEventListener("click", () => window.dispatchEvent(new CustomEvent("rulegate:open", { detail: { tab: "decide", command: "cat .env" } })));
    $("t-matrix").addEventListener("click", () => window.dispatchEvent(new CustomEvent("rulegate:open", { detail: { tab: "matrix" } })));
  } else {
    stage.append(el("div", { class: "t-ask small" }, el("div", { class: "t-who" }, "Owner"), el("p", {}, s.task)));
    stage.append(el("div", { class: "t-panes" }, pane(s.arms.plain, false, now.upto[0]), pane(s.arms.with_hook, true, now.upto[1])));
    for (const body of stage.querySelectorAll(".t-body")) body.scrollTop = body.scrollHeight;
  }
  $("t-say").textContent = now.say;
  $("t-count").textContent = `${step + 1} of ${all.length}`;
  $("t-back").disabled = step === 0;
  $("t-next").textContent = step === all.length - 1 ? "Start over" : "Next";
  if (sound) play();
}

function play() {
  if (audio) audio.pause();
  audio = new Audio(`voice/tour-${step + 1}.mp3`);
  audio.play().catch(() => {});
}

function go(delta) {
  const n = steps(story.scenes[0]).length;
  step = (step + delta + n) % n;
  render();
}

async function startTour() {
  const reply = await fetch("story.json");
  if (!reply.ok) throw new Error(`story.json: HTTP ${reply.status}`);
  story = await reply.json();
  // ?step=<n> opens the tour on its n-th step, so a link can point at one moment of the replay.
  const wanted = Number(new URLSearchParams(location.search).get("step"));
  const count = steps(story.scenes[0]).length;
  if (wanted >= 1) step = Math.min(Math.floor(wanted), count) - 1;
  $("t-next").addEventListener("click", () => go(1));
  $("t-back").addEventListener("click", () => go(-1));
  $("t-sound").addEventListener("click", () => {
    sound = !sound;
    $("t-sound").textContent = sound ? "Sound off" : "Sound on";
    $("t-sound").setAttribute("aria-pressed", String(sound));
    if (sound) play(); else if (audio) audio.pause();
  });
  document.addEventListener("keydown", (event) => {
    // A focused tab, button or field keeps its own keys.
    if ($("watch-view").hidden || event.target.closest("textarea, input, select, nav")) return;
    if (event.key === "Enter" && event.target.closest("button, a")) return;
    if (event.key === "ArrowRight" || event.key === "Enter") { event.preventDefault(); go(1); }
    if (event.key === "ArrowLeft") { event.preventDefault(); go(-1); }
  });
  render();
}

startTour().catch((error) => {
  $("t-say").textContent = "The tour did not load. Reload the page, or open the Decide tab.";
  console.error(error);
});
