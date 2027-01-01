/* The Runs tab: the run queue (add, pause, postpone, reorder, stop), what is running now, and the history of every run.
   The page structure is in index.html; this file fills it. API: dashboard/queue_api.py; the queue's rules: evalkit/runqueue.py.
   Whether a run is running, and who holds the GPU, come from the lease (the API's `state` and `gpu`); nothing is guessed here.
   The pop-up that adds a run is filled once and sits outside what the 5 s refresh redraws, so typing survives it. */
import {ApiError, get, post} from "./api.js";
import {$, card, showError, statePill, toast} from "./dom.js";
import {ago, dt, dur, esc, fmt, pct, plural} from "./format.js";
import {icon} from "./icons.js";
import {UNIT, WORD} from "./labels.js";
import {parallelHref, parallelProgress} from "./parallel.js";
import {cfgHtml} from "./model.js";
import {cfgLabel, cfgStatus, shared, suiteHtml, suiteName} from "./names.js";
import {elapsed, etaBasis, fact, noAnswer, repDuration, repRows, runAnswers, runBar, runCfg, runFacts, runStats, scoreColor} from "./runs.js";
import {studyProgress} from "./studies.js";
import {dragging, initReorder} from "./reorder.js";
import {header, nextSort, onSort, sortRows} from "./table.js";

let formReady = false, previewRun = () => {}, previewKey = "", histMode = "local", histN = 30, histSort = {key: "started", dir: -1}, lastRuns = [];
const what = x => x.kind === "pause" ? `Pause the queue${x.poweroff ? ", then power off" : ""}`
  : x.kind === "explore" ? `Study ${esc(x.study)}`
  : x.kind === "parallel" ? `Parallel test <a href="${parallelHref()}">${esc(x.parallel)}</a>`
  : suiteHtml(x.suite) + ` <span class="muted">·</span> ` + cfgHtml(x.config);
/* an empty part of the queue: click it to add a run */
const emptySlot = text => `<button class="btn addslot" data-act="new">${icon("plus")}${text} Add a run</button>`;
/* the button on an item that puts a pause right behind it */
const pauseAfter = (x, label = "") => `<button class="btn${label ? "" : " icon"}" data-act="add_pause" data-id="${x.id}" title="Pause after this: the queue pauses when it gets there, until you resume it" aria-label="Pause after this">${icon("octagon-pause")}${label}</button>`;
/* what a pause in the queue does, and the button that lets it power the machine off (powerOff) */
const pauseDetail = x => x.poweroff === "authorized" ? "nothing after it starts; the machine powers off a minute later · "
  : x.poweroff ? `<span class="tag warn">a reboot ended the power-off's authorization: give it again</span> · `
  : "nothing after it starts until you resume the queue · ";
const offButton = x => x.poweroff === "authorized" ? "" : `<button class="btn icon" data-act="poweroff" data-id="${x.id}" title="Power the machine off when the queue gets here…" aria-label="Power off here">${icon("power")}</button>`;
/* what stopping a running item keeps: a suite run its answers, a parallel test its complete levels */
const kept = x => x?.kind === "parallel"
  ? {all: "The levels it has finished are kept", lost: "only the level being run now is lost"}
  : {all: "Its answers are kept", lost: "only the answer being generated at this moment is lost"};

async function act(action, body, message) {
  try {
    await post(action, body);
    if (message) toast(message);
  } catch (e) {
    if (!(e instanceof ApiError)) throw e;
    toast(e.message);
  }
  loadRuns().catch(e => showError("runs", e));
}

/** ask for the sudo password that lets pause `id` power the machine off. The field is emptied as soon as it is read and
    whenever the dialog closes; the dialog is outside what the refresh redraws */
function powerOff(id) {
  const d = $("#qoff"), field = $("#qoff-password"), error = $("#qoff-error"), ok = $("#qoff-ok");
  $("#qoff-id").textContent = id;
  error.textContent = "";
  d.onclose = () => { field.value = ""; };
  $("#qoff-cancel").onclick = () => d.close();
  d.querySelector("form").onsubmit = async e => {
    e.preventDefault();
    const password = field.value;
    field.value = error.textContent = "";
    ok.disabled = true;
    try {
      await post("poweroff", {id, password});
      d.close();
      toast(`The machine powers off at pause #${id}`);
      loadRuns().catch(e => showError("runs", e));
    } catch (e) {
      if (!(e instanceof ApiError)) throw e;
      error.textContent = e.message;
      field.focus();
    } finally {
      ok.disabled = false;
    }
  };
  d.showModal();
}

function initForm(q) {
  const picks = q.configs.filter(c => !["test", "archived"].includes(cfgStatus(c)));
  const dup = new Set(picks.map(cfgLabel).filter((l, i, a) => a.indexOf(l) !== i));
  $("#qsuite").insertAdjacentHTML("beforeend", q.suites.map(s => `<option value="${esc(s)}" title="suite ${esc(s)}">${esc(suiteName(s))}</option>`).join(""));
  $("#qconfig").insertAdjacentHTML("beforeend", picks.sort((a, b) => cfgLabel(a).localeCompare(cfgLabel(b))).map(c =>
    `<option value="${esc(c)}" title="config ${esc(c)}">${esc(cfgLabel(c))}${dup.has(cfgLabel(c)) ? ` · ${esc(c)}` : ""}</option>`).join(""));
  previewRun = async () => {
    const s = $("#qsuite").value, c = $("#qconfig").value, ok = s && c, box = $("#qprev");
    $("#qadd").disabled = $("#qfront").disabled = !ok;
    if (!ok) { box.textContent = "Pick a suite and a model variant to see how many answers it adds."; return; }
    const key = s + "|" + c;
    previewKey = key;
    box.textContent = "Checking which answers already exist…";
    let p;
    try {
      p = await get(`/api/queue/preview?suite=${encodeURIComponent(s)}&config=${encodeURIComponent(c)}`);
    } catch (e) {
      if (!(e instanceof ApiError)) throw e;
      if (previewKey === key) box.innerHTML = `<span class="err">${esc(e.message)}</span>`;
      return;
    }
    if (previewKey !== key) return;
    box.innerHTML = (p.to_run === 0 ? `Nothing new to run: all ${plural(p.reused, "answer")} already exist.` :
      `<b style="color:var(--text)">${plural(p.to_run, "new answer")}</b>, ${p.reused} reused` +
      (p.eta_s ? ` · <span title="${esc(etaBasis(p.basis, p.load_s))}" style="cursor:help">roughly ${dur(p.eta_s)}</span>` : "")) +
      (p.sync_due && p.sync_due.length ? ` <span class="tag warn">${esc(WORD.syncDue(p.sync_due))}</span>` : "");
  };
  $("#qsuite").onchange = $("#qconfig").onchange = previewRun;
  const d = $("#qform"), error = $("#qform-error"), buttons = [$("#qadd"), $("#qfront")];
  $("#qform-cancel").onclick = () => d.close();
  d.querySelector("form").onsubmit = async e => {
    e.preventDefault();
    const front = e.submitter === $("#qfront");
    error.textContent = "";
    buttons.forEach(b => { b.disabled = true; });
    try {
      await post("add", {suite: $("#qsuite").value, config: $("#qconfig").value, reps: +$("#qreps").value || null, notes: $("#qnotes").value, front});
      $("#qnotes").value = "";
      d.close();
      toast(front ? "Added at the front of the queue" : "Added to the queue");
      loadRuns().catch(e => showError("runs", e));
    } catch (e) {
      if (!(e instanceof ApiError)) throw e;
      error.textContent = e.message;
    } finally {
      buttons.forEach(b => { b.disabled = false; });
    }
  };
  formReady = true;
}

/** open the pop-up that adds a run. It keeps the last suite and model variant, so what they would add is checked again */
function newRun() {
  $("#qform-error").textContent = "";
  $("#qform").showModal();
  previewRun();
}

/** a run in progress: how far it is, its numbers, and every task with its reps. suite: also name its suite (the title names a collection) */
function runBody(a, suite) {
  const meanCells = m => `<td class="n muted">${fmt(m.tokens)}</td><td></td><td class="n muted">${dur(m.task_duration_s)}</td><td></td><td class="n muted">${pct(m.score)}</td>`;
  const cells = (x, mean) => noAnswer(x) && mean ? `${meanCells(mean)}<td class="muted">${noAnswer(x)}</td>` : noAnswer(x) ? `<td></td><td></td><td class="n">${repDuration(x)}</td><td></td><td></td><td class="muted">${noAnswer(x)}</td>` :
    `<td class="n">${fmt(x.gen_tokens)}</td><td class="n">${fmt(x.gen_tps, 1)}</td><td class="n">${repDuration(x)}</td>
     <td class="n">${x.gpu_power_avg_w ? fmt(x.gpu_power_avg_w) + " " + UNIT.watt : "–"}</td>
     <td class="n" style="color:${scoreColor(x)}">${x.status !== "ok" ? "failed" : pct(x.score)}</td>
     <td class="muted">${ago(x.finished_at)}${x.run_id !== a.run_id ? ` · run #${x.run_id}` : ""}</td>`;
  return `${suite ? `<div class="part">${suiteHtml(a.suite)}${runFacts({...a, collection: null})}</div>` : ""}${runBar(a)}
    ${runStats(a)}
    <div style="overflow:auto"><table style="margin-top:12px"><tr><th>task</th><th class="n">generated tokens</th><th class="n" title="Generation speed">${UNIT.tps}</th><th class="n">duration</th><th class="n">power</th><th class="n">score</th><th>finished</th></tr>
    ${repRows(a, 7, cells, meanCells)}</table></div>`;
}

/** the worker, whether the queue is paused and who holds the GPU (q.gpu, from the lease) with the two queue-wide actions:
    Pause queue (nothing new starts; the running item finishes) and Stop now (pause, and put the running item back in line).
    The worker starts itself when a run is queued and stops when none is left, so no worker is the normal idle state;
    q.worker_needed (runqueue.read) is the one case that asks for Start worker: work waits and no worker runs. */
function status(q, run, wait) {
  const stopping = run && (run.postpone || run.requeue || run.cancel);
  const g = q.gpu, outside = g && g.queue_item_id == null;   // a lease held for no queue item: a run started by hand
  const text = q.worker_needed ? "Worker not running: the waiting runs will not start until it does."
    : q.paused ? `Queue paused: nothing new starts.${run ? stopping ? " The running item is stopping." : " The running item finishes." : ""}`
    : outside ? "Waiting: a run started outside the queue is using the GPU."
    : run ? "Working through the queue." : wait.length ? "Starting the next run…" : "Idle: adding a run starts the worker.";
  const state = q.worker_needed ? "stopped" : q.paused ? "paused" : q.worker_alive ? "on" : "idle";
  const btn = q.worker_needed ? `<button class="btn primary" data-act="start">${icon("play")}Start worker</button>`
    : q.paused ? `<button class="btn primary" data-act="resume" title="The queue goes on with its next item. One that Stop now stopped continues from what it has.">${icon("play")}Resume queue</button>`
    : `<button class="btn" data-act="pause" title="Nothing new starts. The running item finishes.">${icon("pause")}Pause queue</button>`;
  const stop = run ? `<button class="btn danger" data-act="stop-now" data-kind="${run.kind ?? ""}" ${stopping ? "disabled" : ""} title="Pause the queue and stop the running item now. ${kept(run).all} and it goes back in line: Resume queue continues it.">${icon("square")}Stop now</button>` : "";
  return `<div class="card" style="display:flex;gap:14px;align-items:center;flex-wrap:wrap">
    <span class="pill ${q.worker_needed ? "failed" : q.paused || !q.worker_alive ? "waiting" : "running"}">Worker ${state}</span><span>${text}</span>
    <span class="muted" style="font-size:12px" title="${g ? esc(g.text) : ""}">GPU: ${g ? esc(g.text.slice(0, 110)) : "free"}</span>
    <span style="margin-left:auto" class="qacts">${btn}${stop}</span></div>`;
}

/** what /api/live says is in progress, whatever its kind: {title, facts, body(item)}, or null. Only the holder of the GPU
    lease is live, so there is at most one. item: the queue item it belongs to, when it has one */
function inProgress(lv) {
  const [a] = lv.active, [s] = lv.studies, [p] = lv.parallels;
  if (a) return {title: `${suiteHtml(a.suite)} <span class="muted">·</span> ${cfgHtml(a.config)}`, facts: runFacts(a), body: item => runBody(a, item && a.suite !== item.suite)};
  if (s) return {title: `Study ${esc(s.study)}`, facts: `<span class="runfacts">${elapsed(s.started_at, `Study run #${s.id}`)}</span>`, body: () => studyProgress(s)};
  if (p) return {title: `Parallel test <a href="${parallelHref(p.run.id)}">${esc(p.run.test)}</a>`, facts: `<span class="runfacts">${elapsed(p.run.started_at, "Parallel test")}</span>`, body: () => parallelProgress(p)};
  return null;
}

/** the item the queue is running, with its buttons, and what is in progress. The lease (q.gpu) says whether that belongs to
    the item; when it is held for no item, it was started outside the queue and gets a card of its own, which the item waits for. */
function nowRunning(q, run, wait, lv) {
  const live = inProgress(lv), holder = q.gpu?.queue_item_id, own = live && run && holder === run.id;
  const title = run || live ? icon("loader-circle", "spin run") + `Now running<span class="livepill"><i></i>In progress</span>` : icon("play") + "Now running";
  const other = live && (run ? holder == null : true) ? card(title + live.facts, `<div class="now">${live.title}</div>${holder == null ? `<div class="tag" style="margin-bottom:10px">Started outside the queue</div>` : ""}${live.body()}`, "", "runcard") : "";
  if (run) {
    const stopping = run.postpone || run.requeue || run.cancel;
    const before = run.starts > 1 ? fact("rotate-ccw", dur(run.ran_s || 0), `Continued: this is part ${run.starts}; it ran ${dur(run.ran_s || 0)} before`) : "";
    const facts = `<span class="runfacts">${before}${elapsed(run.started, `Queue item #${run.id}`)}${fact("list-ordered", `#${run.id}`, `Queue item ${run.id}`)}</span>`;
    const ending = run.postpone ? `<span class="pill partial">postponing…</span>` : run.requeue ? `<span class="pill partial">stopping…</span>` : run.cancel ? `<span class="pill fail">stopping…</span>` : "";
    return other + card((other ? icon("clock") + "Next, when the GPU is free" : title) + ending + facts, `<div class="now t">${what(run)}</div>${run.notes ? `<div class="tag">${esc(run.notes)}</div>` : ""}
      ${own ? live.body(run) : `<div class="empty">${other ? "Waiting for the GPU." : "Starting: nothing to show yet."}</div>`}
      <div class="qacts" style="margin-top:12px"><button class="btn" data-act="postpone" data-id="${run.id}" ${stopping ? "disabled" : ""} title="Postpone this item: it stops now and the queue goes on without it. ${kept(run).all}; Requeue continues where it stopped">${icon("calendar-clock")}Postpone</button>${pauseAfter(run, "Pause after this")}<button class="btn danger" data-act="cancel-run" data-kind="${run.kind ?? ""}" data-id="${run.id}" ${stopping ? "disabled" : ""}>${icon("square")}Stop for good</button></div>`, other ? "margin-top:16px" : "", "runcard");
  }
  if (other) return other;
  return card(title, !wait.length ? emptySlot("Nothing is running.")
    : `<div class="empty">${q.worker_needed ? "Start the worker to run the queue." : "The next run starts as soon as the GPU is free."}</div>`);
}

const detail = x => {
  const e = x.estimate || {};
  if (e.to_run == null && e.eta_s) return `<span title="${esc(e.basis)}" style="cursor:help">~${dur(e.eta_s)}</span> · `;   // a study or parallel test
  return `${e.to_run != null ? `${plural(e.to_run, "new answer")}${e.reused ? `, ${e.reused} reused` : ""}${e.eta_s ? ` · <span title="${esc(etaBasis(e.basis, e.load_s))}" style="cursor:help">~${dur(e.eta_s)}</span>` : ""} · ` : ""}`;
};

function upNext(wait) {
  const tot = wait.reduce((s, x) => s + ((x.estimate || {}).eta_s || 0), 0), unk = wait.filter(x => x.kind !== "pause" && !(x.estimate || {}).eta_s && (x.estimate || {}).to_run !== 0).length;
  const body = wait.length ? wait.map((x, i) => `<div class="qrow line" data-id="${x.id}"><span class="qgrip" title="Drag to move">${icon("grip-vertical")}</span>
      <input type="text" inputmode="numeric" class="qplace" value="${i + 1}" data-id="${x.id}" autocomplete="off" title="Place in the queue: type another number to move it there" aria-label="Place in the queue"><div><div class="t">${what(x)}</div>
      <div class="s">queue #${x.id} · ${x.kind === "pause" ? pauseDetail(x) : detail(x)}added ${ago(x.added)}${x.reps ? ` · ${x.reps} reps` : ""}${x.notes ? ` · ${esc(x.notes)}` : ""}</div></div>
      <div class="qacts">${x.kind === "pause" ? offButton(x) : pauseAfter(x)}<button class="btn icon" data-act="postpone" data-id="${x.id}" title="Postpone: set it aside for later, until you requeue it" aria-label="Postpone">${icon("calendar-clock")}</button>
      <button class="btn icon danger" data-act="cancel" data-id="${x.id}" title="Cancel: take it out of the queue (what it has made stays in the database)" aria-label="Cancel">${icon("x")}</button></div></div>`).join("")
    : emptySlot("The queue is empty.");
  return card(`${icon("list-ordered")}Up next <span class="muted" style="font-weight:400">${wait.length || ""}${tot ? ` · ~${dur(tot)} in all${unk ? ` (+${unk} without an estimate)` : ""}` : ""}</span><button class="btn icon addrun" data-act="new" title="Add a run at the end of the queue" aria-label="Add a run">${icon("plus")}</button>`, body, "margin-top:16px");
}

const postponed = items => items.length ? card(`${icon("calendar-clock")}Postponed <span class="muted" style="font-weight:400">${items.length} · set aside for later, skipped until you requeue it; it then continues from what it has</span>`,
  items.map(x => `<div class="qrow"><span class="qnum"></span><div><div class="t">${what(x)}</div>
    <div class="s">queue #${x.id} · postponed ${ago(x.postponed_at)}${x.ran_s ? ` after ${dur(x.ran_s)} of running` : " before it started"}${(x.estimate || {}).to_run != null && !x.ran_s ? ` · ${plural(x.estimate.to_run, "new answer")}` : ""}${x.reps ? ` · ${x.reps} reps` : ""}${x.notes ? ` · ${esc(x.notes)}` : ""}</div></div>
    <div class="qacts"><button class="btn primary" data-act="requeue" data-id="${x.id}" title="Put it back in line at its old place">${icon("list-plus")}Requeue</button><button class="btn icon danger" data-act="cancel" data-id="${x.id}" title="Cancel: take it out of the queue (what it has made stays in the database)" aria-label="Cancel">${icon("x")}</button></div></div>`).join(""), "margin-top:16px") : "";

const problems = items => items.length ? card(`${icon("circle-exclamation-point")}Queue problems <span class="muted" style="font-weight:400">runs the queue could not finish; their logs say why</span>`,
  items.slice(0, 20).map(x => `<div class="qrow"><span class="qnum"></span><div><div class="t">${what(x)}</div>
    <div class="s">${dt(x.started || x.added)}${x.started && x.finished ? ` · took ${dur(x.finished - x.started)}` : ""}${x.rc ? ` · exit ${x.rc}` : ""}${x.log ? ` · ${esc(x.log)}` : ""}</div></div>
    <div class="qacts">${statePill(x.state)}${x.state === "interrupted" ? `<button class="btn" data-act="requeue" data-id="${x.id}" title="Put it back in line at its old place">${icon("list-plus")}Requeue</button>` : `<button class="btn" data-act="retry" data-id="${x.id}">${icon("rotate-ccw")}Run again</button>`}<button class="btn icon danger" data-act="remove" data-id="${x.id}" title="Remove: take it off this list (its log and results are kept)" aria-label="Remove">${icon("trash")}</button></div></div>`).join(""), "margin-top:16px") : "";

/* ---- history: every run in the database (/api/runs) ---- */
const HIST = [
  {key: "id", label: "#", num: true, value: x => x.run_id},
  {key: "state", label: "state", value: x => x.state},
  {key: "suite", label: "suite", value: x => suiteName(x.suite)},
  {key: "config", label: "model variant", value: x => cfgLabel(x.config)},
  {key: "answers", label: "answers", num: true, value: x => x.samples},
  {key: "score", label: "score", num: true, value: x => x.score},
  {key: "tokens", label: "generated tokens", num: true, value: x => x.gen_tokens},
  {key: "duration", label: "duration", num: true, value: x => x.finished_at ? x.duration_s : (x.last_sample || x.started_at) - x.started_at},
  {key: "started", label: "started", num: true, right: false, value: x => x.started_at},
  {key: "notes", label: "notes", value: x => x.notes || null},
];

function history() {
  const r = lastRuns, imp = x => !!x.imported, rs = r.filter(x => histMode === "all" || (histMode === "imported") === imp(x));
  const n = k => r.filter(x => x.state === k).length, ans = r.reduce((a, x) => a + (x.samples || 0), 0);
  const sel = `<select id="hmode" aria-label="Which runs">${[["local", "Run on this machine"], ["imported", "Imported"], ["all", "All runs"]].map(([k, l]) => `<option value="${k}" ${k === histMode ? "selected" : ""}>${l}</option>`).join("")}</select>`;
  const sorted = sortRows(rs, HIST, histSort).slice(0, histN);
  $("#qhist").innerHTML = card(`${icon("rotate-ccw-clock")}History <span class="muted" style="font-weight:400">${r.length} runs (${r.filter(x => !imp(x)).length} here, ${r.filter(imp).length} imported) · ${fmt(ans)} answers${n("running") ? ` · ${n("running")} running` : ""}${n("stalled") ? ` · <span style="color:var(--bad)">${n("stalled")} stalled</span>` : ""}</span><span style="float:right;margin-top:-6px">${sel}</span>`,
    `<div style="overflow:auto"><table><tr><th></th>${header(HIST, histSort, "history")}</tr>
    ${sorted.map(x => `<tr><td>${imp(x) || x.state === "running" ? "" : `<button class="btn icon" data-act="again" data-suite="${esc(x.suite)}" data-config="${esc(x.config)}" title="Queue ${esc(suiteName(x.suite))} · ${esc(cfgLabel(x.config))} again (reuses its answers)" aria-label="Queue again">${icon("rotate-ccw")}</button>`}</td>
      <td class="n">${x.run_id}</td><td>${statePill(x.state)}</td><td>${suiteHtml(x.suite)}</td><td>${runCfg(x)}</td>${runAnswers(x)}
      <td class="n">${pct(x.score)}</td><td class="n">${fmt(x.gen_tokens)}</td><td class="n">${dur(x.finished_at ? x.duration_s : (x.last_sample || x.started_at) - x.started_at)}</td>
      <td class="muted">${dt(x.started_at)}</td><td class="muted" style="max-width:260px;overflow:hidden;text-overflow:ellipsis" title="${esc(x.notes || "")}">${esc(x.notes || "")}</td></tr>`).join("")}</table></div>
    ${rs.length > histN ? `<div style="margin-top:12px"><button class="btn" data-act="more">Show ${Math.min(50, rs.length - histN)} more of ${rs.length - histN}</button></div>` : ""}`, "margin-top:16px");
  $("#hmode").onchange = e => { histMode = e.target.value; histN = 30; history(); };
}

export async function loadRuns() {
  const [q, lv, runs] = await Promise.all([get("/api/queue"), get("/api/live"), get("/api/runs")]);
  if (!formReady) initForm(q);
  const items = q.items, run = items.find(x => x.state === "running"), wait = items.filter(x => x.state === "waiting");
  $("#qstatus").innerHTML = status(q, run, wait);
  $("#qnow").innerHTML = nowRunning(q, run, wait, lv);
  if (!dragging() && !document.activeElement.matches(".qplace")) $("#qnext").innerHTML = upNext(wait);   // a redraw would end the drag or take the typed number
  $("#qpostponed").innerHTML = postponed(items.filter(x => x.state === "postponed"));
  $("#qdone").innerHTML = problems(items.filter(x => ["failed", "interrupted"].includes(x.state)).reverse());
  lastRuns = runs;
  history();
}

/** one click handler for every button of the tab; the buttons say what they do in data-act */
export function initRuns() {
  const root = $("#runs");
  root.addEventListener("click", e => {
    const b = e.target.closest("button[data-act]");
    if (!b) return;
    const id = +b.dataset.id, a = b.dataset.act;
    if (a === "new") newRun();
    else if (a === "more") { histN += 50; history(); }
    else if (a === "cancel-run") {
      const x = $("#qnow .t").textContent;
      if (confirm(`Stop ${x} for good?\n\nIt leaves the queue. ${kept(b.dataset).all}; to continue later, use Postpone instead.`)) act("cancel", {id}, "Stopping the run…");
    }
    else if (a === "again") act("add", {suite: b.dataset.suite, config: b.dataset.config}, `Queued ${suiteName(b.dataset.suite)} · ${cfgLabel(b.dataset.config)}`);
    else if (a === "poweroff") powerOff(id);
    else if (a === "add_pause") act("add_pause", {after: id}, "Pause added");
    else if (a === "pause") act("pause", {}, "Queue paused");
    else if (a === "resume") act("resume", {}, "The queue goes on");
    else if (a === "stop-now") {
      const x = $("#qnow .t")?.textContent || "the running item";
      if (confirm(`Stop now: pause the queue and stop ${x}?\n\n${kept(b.dataset).all} and it goes back in line, so Resume queue continues it; ${kept(b.dataset).lost}.`)) act("stop", {}, "Pausing the queue and stopping the running item…");
    }
    else if (a === "postpone") act("postpone", {id}, "Postponed");
    else if (a === "requeue") act("requeue", {id}, "Back in the queue");
    else if (a === "cancel") act("cancel", {id}, "Cancelled");
    else if (a === "remove") act("cancel", {id}, "Removed from the list");   // cancelling a finished item takes it off the list
    else if (a === "retry") act("retry", {id}, "Added to the queue again");
    else if (a === "start") act("start", {}, "Worker started");
    else act(a, b.dataset.id ? {id} : {});
  });
  initReorder($("#qnext"), (id, place) => act("move", {id, place}));
  onSort(root, "history", key => { histSort = nextSort(histSort, key, HIST); history(); });
}
