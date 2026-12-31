/* The Results tab: browse collections, their suites and the suites' tasks with one model variant selected, and read
   how it answered: its score everywhere, and at a task its answers with the reasons for their grades. Everything comes
   from evalkit/results.py (and, for the models of a suite, the leaderboard); this file picks and draws.
   The address says what is shown: #results/<collection>/<suite>/<task>?config=<config>, any part from the right left
   out; a task may follow a collection directly. The config is kept in this browser for the next visit.
   Model output is shown as plain text only (esc). */
import {ApiError, get} from "./api.js";
import {heat} from "./charts.js";
import {$, card, keepScroll} from "./dom.js";
import {dt, dur, esc, fmt, pct, plural} from "./format.js";
import {ANSWER, COLUMN, RESULT, SHOWS, UNIT, WORD} from "./labels.js";
import {archTag, cfgIcons, effTag, impTag, modelCell, naCell, oodTag} from "./model.js";
import {suiteName} from "./names.js";

const KEPT = "evalkit-results-config", LONG = 2500;
let tree = null, page = null, at = null, lastHash = "", gen = 0, treeKey = "", pageKey = "", onlyOpen = false;
const folds = new Map();    // tree node -> open or closed by hand; else the nodes on the way to what is shown are open
const full = new Set();     // long texts shown whole
const read = new Map();     // earlier answers that are open: id -> the answer

/** the address of a place in this tab; scope: a collection or suite, suite: a suite in it */
export function resultsHref({scope, suite, task, config}) {
  const path = [scope, suite === scope ? null : suite, task].filter(Boolean).map(encodeURIComponent);
  return "#" + ["results", ...path].join("/") + (config ? `?config=${encodeURIComponent(config)}` : "");
}

const scopeOf = name => tree.scopes.find(s => s.name === name);
/** where the address points: {top, suite, task} as entries of the tree (null: not that deep) */
function resolve(parts) {
  const unknown = x => new ApiError(404, `no suite or task ${x} here`);
  if (!parts.length) return {top: null, suite: null, task: null};
  let top = scopeOf(parts[0]);
  if (top && !topScopes().includes(top)) {   // a suite on its own is shown in the largest collection that has it
    top = topScopes().find(s => s.collection?.includes(parts[0]));
    parts = [top.name, ...parts];
  }
  if (!top) throw unknown(parts[0]);
  let suite = top.collection ? null : top, rest = parts.slice(1);
  if (!suite && rest.length && top.collection.includes(rest[0])) suite = scopeOf(rest.shift());
  if (!rest.length) return {top, suite, task: null};
  if (!suite) suite = top.collection.map(scopeOf).find(s => s.tasks.some(t => t.task_id === rest[0]));
  const task = suite?.tasks.find(t => t.task_id === rest[0]);
  if (!task) throw unknown(rest[0]);
  return {top, suite, task};
}
const hrefTo = (o = {}) => resultsHref({scope: at.top?.name, suite: at.suite?.name, task: at.task?.task_id, config: tree.config, ...o});

/* ---- numbers ---- */
const taskName = id => id.slice(id.indexOf(".") + 1);
const allPassed = t => t.numbers?.pass === 1 && t.numbers.graded === t.reps;
const waits = u => u ? u.judge + u.rejudge + u.grader : 0;
/** the score of a scope or task as text, with why there is none: [text, tooltip, score] */
function scoreText(x, graded = true) {
  if (x.na) return [WORD.na, WORD.naTip(x.na), null];
  if (x.expected === 0) return [WORD.na, "This model cannot take any of its tasks.", null];
  if (!x.numbers) return ["not run", "No answer that counts yet.", null];
  if (!graded) return ["no score", "This suite measures speed; its answers are not graded.", null];
  if (x.numbers.score == null) return ["to grade", "Its answers wait for a grade.", null];
  return [pct(x.numbers.score), `${x.numbers.graded} of ${plural(x.numbers.answers, "answer")} graded`, x.numbers.score];
}
const badge = (x, graded) => {
  const [text, tip, score] = scoreText(x, graded);
  return `<span class="rs ${score == null ? "none" : ""}" style="${score == null ? "" : `background:${heat(score)}`}" title="${esc(tip)}">${text}</span>`;
};
const scoreCell = (x, graded) => x.na ? naCell(x.na) : `<td class="n">${badge(x, graded)}</td>`;

/* ---- the tree ---- */
const topScopes = () => {
  const inside = new Set(tree.scopes.flatMap(s => s.collection || []));
  return [...tree.scopes.filter(s => s.collection).sort((a, b) => b.n_tasks - a.n_tasks), ...tree.scopes.filter(s => !s.collection && !inside.has(s.name))];
};
const visible = s => s.tasks.filter(t => !onlyOpen || !tree.config || !allPassed(t));

function node(key, level, href, name, tip, on, x, graded, children) {
  const open = children && (folds.get(key) ?? (at.top && [at.top.name, `${at.top.name}/${at.suite?.name}`].includes(key)));
  return `<li><div class="rn l${level}${on ? " on" : ""}">${children ? `<button class="fold" type="button" data-fold="${esc(key)}" aria-expanded="${!!open}" aria-label="${esc(name)}"></button>` : "<span></span>"}
    <a href="${esc(href)}" title="${esc(tip)}"${on ? ` aria-current="page"` : ""}>${esc(name)}</a>${tree.config ? badge(x, graded) : ""}</div>${open ? `<ul>${children()}</ul>` : ""}</li>`;
}
function treeHtml() {
  const config = tree.config;
  const tasksOf = (top, s) => () => visible(s).map(t => node(`${top}/${s.name}/${t.task_id}`, 3, resultsHref({scope: top, suite: s.name, task: t.task_id, config}),
    taskName(t.task_id), `${t.title} (${t.task_id})`, at.task === t && at.suite === s && at.top.name === top, t, s.graded_suite)).join("")
    || `<li class="muted rn l3"><span></span>every task passed</li>`;
  const suite = (top, s, level) => node(top === s.name ? top : `${top}/${s.name}`, level, resultsHref({scope: top, suite: s.name, config}), s.name, s.description || "",
    at.suite === s && !at.task && at.top.name === top, s, s.graded_suite, tasksOf(top, s));
  return `<ul>${topScopes().map(s => !s.collection ? suite(s.name, s, 1) : node(s.name, 1, resultsHref({scope: s.name, config}), s.name, s.description || "",
    at.top === s && !at.suite, s, true, () => s.collection.map(n => suite(s.name, scopeOf(n), 2)).join(""))).join("")}</ul>`;
}

/* ---- a collection or suite ---- */
const tags = n => n ? impTag(n.imported_answers === n.answers, n.imported_answers) + oodTag(n.out_of_date) : "";
const crumbs = () => `<div class="crumbs" role="navigation" aria-label="Where you are">${[`<a href="${esc(resultsHref({config: tree.config}))}">All</a>`,
  at.top && `<a href="${esc(resultsHref({scope: at.top.name, config: tree.config}))}">${esc(at.top.name)}</a>`,
  at.suite && at.suite !== at.top && `<a href="${esc(hrefTo({task: null}))}">${esc(at.suite.name)}</a>`,
  at.task && `<span>${esc(at.task.task_id)}</span>`].filter(Boolean).join(" › ")}</div>`;

function childTable(title, items) {
  const num = (x, k, f) => `<td class="n">${x.numbers ? f(x.numbers[k]) : "–"}</td>`;
  return card(title, `<div class="hs"><table><tr><th>name</th>${tree.config ? `<th class="n">score</th><th class="n">${COLUMN.pass[0]}</th><th class="n">${COLUMN.answers[0]}</th><th class="n">${COLUMN.task_duration_s[0]}</th><th class="n">${COLUMN.tps[0]}</th>` : `<th class="n">tasks</th>`}</tr>
    ${items.map(({x, href, name, sub, graded, of}) => `<tr><td><a href="${esc(href)}">${esc(name)}</a>${tree.config ? tags(x.numbers) : ""}<div class="tag wraps">${esc(sub)}</div></td>${tree.config
      ? `${scoreCell(x, graded)}${num(x, "pass", pct)}<td class="n">${x.na ? "–" : `${x.numbers?.answers ?? 0}/${of}`}</td>${num(x, "task_duration_s", dur)}${num(x, "tps", v => fmt(v, 1))}`
      : `<td class="n">${x.n_tasks ?? ""}</td>`}</tr>`).join("")}</table></div>`, "margin-top:16px");
}
const scopeItem = (s, href) => ({x: s, href, name: s.name, sub: suiteName(s.name), graded: s.collection ? true : s.graded_suite, of: s.expected});

function modelTable(board) {
  const rows = board.rows.filter(r => r.status !== "archived" || r.config === tree.config);
  const none = board.cannot_take.map(c => `<tr><td>${modelCell("", c.config, c.label, "")}</td>${naCell(c.why)}<td colspan="4"></td></tr>`).join("");
  return card("Every model variant here", `<div class="hs"><table class="rmodels"><tr>${["model", "score", "pass", "answers", "task_duration_s", "tps"].map((k, i) => `<th class="${i ? "n" : ""}" title="${esc(COLUMN[k][1])}">${COLUMN[k][0]}</th>`).join("")}</tr>
    ${rows.map(r => `<tr class="${r.config === tree.config ? "on" : ""}"><td><a href="${esc(hrefTo({config: r.config}))}" title="config ${esc(r.config)}">${esc(r.label)}</a>${cfgIcons(r.config)}${effTag(r.config)}${r.status === "archived" ? archTag() : ""}${impTag(r.imported, r.imported_answers)}${oodTag(r.out_of_date)}</td>
      <td class="n"><span class="rs" style="background:${heat(r.score)}">${pct(r.score)}</span></td><td class="n">${pct(r.pass)}</td><td class="n">${r.answers}/${r.expected}</td><td class="n">${dur(r.task_duration_s)}</td><td class="n">${fmt(r.tps, 1)}</td></tr>`).join("")}${none}</table></div>`, "margin-top:16px");
}

function scopePage() {
  const s = at.suite || at.top, config = tree.config;
  const pick = config ? "" : `<p class="muted">Select a model variant above${s ? " or in the list below" : ""} to see how it did.</p>`;
  if (!s) return crumbs() + pick + childTable("Collections and suites", topScopes().map(x => scopeItem(x, resultsHref({scope: x.name, config}))));
  const n = s.numbers, stat = (l, v, t = "") => `<div title="${esc(t)}"><i>${l}</i><b>${v}</b></div>`;
  const items = s.collection ? s.collection.map(scopeOf).map(x => scopeItem(x, resultsHref({scope: s.name, suite: x.name, config})))
    : visible(s).map(t => ({x: t, href: hrefTo({task: t.task_id}), name: t.task_id, sub: t.title, graded: s.graded_suite, of: t.reps}));
  return `${crumbs()}<div class="card"><h3>${esc(suiteName(s.name))}</h3><div class="muted wraps">${esc(s.description || "")}</div>${config ? `<div class="dst">
      ${stat("score", badge(s, s.collection ? true : s.graded_suite))}${stat("pass", pct(n?.pass), COLUMN.pass[1])}${stat("answers", `${n?.answers ?? 0}/${s.expected}`, COLUMN.answers[1])}
      ${stat(COLUMN.task_duration_s[0], dur(n?.task_duration_s), COLUMN.task_duration_s[1])}${stat("generation speed", n?.tps == null ? "–" : `${fmt(n.tps, 1)} ${UNIT.tps}`, COLUMN.tps[1])}${stat("to grade", waits(s.unscored), s.unscored ? WORD.unscoredTip(s.unscored) : "")}</div>` : ""}</div>${pick}
    ${childTable(s.collection ? "Suites" : "Tasks", items)}${modelTable(page)}`;
}

/* ---- a task ---- */
/** text as it is, in a box that scrolls; a long one can be shown whole */
function textBox(key, text, cls = "") {
  const long = text.length > LONG || text.split("\n").length > 24;
  return `<div class="txt ${cls} ${full.has(key) ? "full" : ""}" tabindex="0">${esc(text)}</div>${long ? `<button class="btn more" type="button" data-full="${esc(key)}">${full.has(key) ? "Show less" : `Show all (${plural(text.length, "character")})`}</button>` : ""}`;
}
const value = v => typeof v === "string" ? v : JSON.stringify(v);
const more = (key, title, body) => `<details data-k="${esc(key)}"><summary>${title}</summary>${body}</details>`;

function questionHtml(q, key) {
  const answer = q.expected ?? q.reference ?? q.answer_key;
  const name = q.expected != null ? "Expected" : q.reference != null ? "Reference for the judge" : "Answer key";
  return `${q.harness ? `<p class="tag">A harness runs this task and builds the real conversation; this text describes it.</p>` : ""}
    ${q.system ? `<h4>System prompt</h4>${textBox(key + "-system", q.system)}` : ""}
    ${q.turns.map((t, i) => `<h4>${t.role === "user" ? "User" : "Assistant"}, earlier</h4>${textBox(`${key}-turn${i}`, t.content)}`).join("")}
    ${q.turns.length ? "<h4>User, the message it answers</h4>" : ""}${textBox(key + "-prompt", q.prompt || "")}
    ${q.image ? `<img class="qimg" src="${esc(q.image)}" alt="The image that comes with the question">` : ""}
    ${answer != null ? `<h4>${name}</h4>${textBox(key + "-key", value(answer), "key")}` : ""}`;
}

const mark = r => `<span class="res ${r}">${RESULT[r]}</span>`;
function whyHtml(g, key) {
  const w = g.why, judge = g.kind === "judge";
  const line = r => `<tr><td>${mark(r.result)}</td><td class="wrap">${esc(r.what)}${r.in_pass_bar ? ` <span class="tag" title="It must be met in full for the answer to pass.">needed to pass</span>` : ""}</td><td class="wrap">${esc(r.note)}</td></tr>`;
  const table = rows => `<table class="why"><tr><th>result</th><th>${judge ? "rubric item" : "check"}</th><th>${judge ? "the judge's note" : "message"}</th></tr>${rows.map(line).join("")}</table>`;
  const met = w.rows.filter(r => r.result === "met"), other = w.rows.filter(r => r.result !== "met");
  const split = !judge && met.length > 6;   // many tests: what went wrong first, the rest one click away
  return `${g.override_reason ? `<p><b>Corrected by hand:</b> ${esc(g.override_reason)}</p>` : ""}
    ${w.summary ? `<p class="wrap">${esc(w.summary)}</p>` : ""}
    ${w.facts.length ? `<dl class="facts">${w.facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(value(v))}</dd>`).join("")}</dl>` : ""}
    ${split ? (other.length ? table(other) : "") + more(key + "-met", `${plural(met.length, "check")} met`, table(met)) : w.rows.length ? table(w.rows) : ""}
    ${w.minor.length ? `<p><b>Minor issues:</b></p><ul class="minor">${w.minor.map(m => `<li>${esc(value(m))}</li>`).join("")}</ul>` : ""}
    <div class="tag" title="${esc(g.grader_version)}">graded by ${esc(g.grader)}${g.judge_model ? ` (${esc(g.judge_model)})` : ""}, ${dt(g.created_at)}</div>`;
}

const verdict = a => a.score == null ? "" : `<span class="pill ${a.passed ? "pass" : "fail"}">${a.passed ? "passed" : "not passed"} · ${pct(a.score)}</span>`;

/** one answer: its score and why, its text, its reasoning and measurements */
function answerHtml(a, key) {
  const [first, ...others] = a.grades;
  const why = first?.primary ? whyHtml(first, key) : `<p class="muted">${a.grading ? ANSWER.grading[a.grading] : "Not graded."}</p>`;
  const rest = first?.primary ? others : a.grades;
  const facts = [["answer", `#${a.sample_id}, run #${a.run_id}`], ["made", dt(a.started_at)], ["config version", `v${a.config_version}${a.imported ? " (imported)" : ""}`], ["duration", dur(a.duration_s)],
    ["generated tokens", fmt(a.gen_tokens)], ["generation speed", a.gen_tps == null ? "–" : `${fmt(a.gen_tps, 1)} ${UNIT.tps}`], ["prompt tokens", fmt(a.prompt_tokens)],
    ["energy", a.gpu_energy_j == null ? "–" : `${fmt(a.gpu_energy_j)} ${UNIT.joule}`], ["how it ended", ANSWER.ended[a.ended_by] || "not known"], ["the server's own word", a.finish_reason || "–"]];
  const cut = a.ended_by && a.ended_by !== "model" ? `<p class="tag warn">How it ended: ${ANSWER.ended[a.ended_by]}.</p>` : "";
  return `${a.state === "error" ? `<p class="err wrap">${esc(a.error_detail || a.error_kind)}</p>` : `<h4>Why this score</h4>
      ${a.judge === "out_of_date" ? `<p class="tag warn">${ANSWER.oldJudge}</p>` : ""}${cut}${why}`}
    ${a.content || a.state !== "error" ? `<h4>Answer</h4>${a.content ? textBox(key + "-answer", a.content) : `<p class="muted">The model wrote no answer${a.reasoning ? ", only reasoning" : ""}.</p>`}` : ""}
    ${a.reasoning ? more(key + "-reasoning", `Reasoning (${plural(a.reasoning.length, "character")})`, textBox(key + "-reasoningtext", a.reasoning)) : ""}
    ${rest.length ? more(key + "-grades", `Other grades (${rest.length}), not used for the score`, rest.map((g, i) => `<div class="other">${verdict(g)}${whyHtml(g, `${key}-g${i}`)}</div>`).join("")) : ""}
    ${more(key + "-facts", "Speed and tokens", `<dl class="facts">${facts.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl>`)}`;
}

function repCard(r) {
  const a = r.answer, tag = a && (a.outdated_config || a.outdated_limit) && a.state !== "error" ? ` <span class="pill outdated" title="${esc(WORD.outdatedTip)}">${WORD.outdated}</span>` : "";
  const state = r.shows === "answer" ? verdict(a) || `<span class="pill waiting">${ANSWER.pill[a.grading]}</span>` : `<span class="pill ${r.shows === "failed" ? "fail" : "waiting"}">${SHOWS[r.shows][0]}</span>`;
  return card(`Rep ${r.rep} ${state}${tag}`, r.shows === "answer" ? answerHtml(a, "rep" + r.rep)
    : `<p class="muted">${esc(r.shows === "na" ? WORD.naTip(r.na) : SHOWS[r.shows][1])}</p>${a ? answerHtml(a, "rep" + r.rep) : ""}`);
}

const why = a => a.state !== "ok" ? ANSWER.state[a.state] : a.outdated_task ? ANSWER.oldTask : a.na ? WORD.na : a.outdated_config ? ANSWER.oldConfig : a.outdated_limit ? ANSWER.oldLimit : ANSWER.newer;
function earlierHtml(list) {
  if (!list.length) return "";
  return card("Other answers to this task", `<p class="muted" style="margin-top:0">Kept in the database, not part of the score.</p><table><tr><th>rep</th><th>made</th><th>why it does not count</th><th class="n">score</th><th></th></tr>
    ${list.map(a => `<tr><td>${a.rep}</td><td>${dt(a.started_at)}</td><td class="wrap">${esc(why(a))}<div class="tag">${esc(a.superseded_note || a.invalid_note || "")}</div></td><td class="n">${pct(a.score)}</td>
      <td class="n"><button class="btn" type="button" data-read="${a.sample_id}" aria-expanded="${read.has(a.sample_id)}">${read.has(a.sample_id) ? "Close" : "Read"}</button></td></tr>
      ${read.has(a.sample_id) ? `<tr class="opened"><td colspan="5">${read.get(a.sample_id).question.is_current ? "" : more(`old${a.sample_id}-q`, `The question as it was (version ${read.get(a.sample_id).question.version})`, questionHtml(read.get(a.sample_id).question, `old${a.sample_id}`))}${answerHtml(read.get(a.sample_id), `old${a.sample_id}`)}</td></tr>` : ""}`).join("")}</table>`, "margin-top:16px");
}

function taskPage() {
  const d = page, ts = at.suite.tasks, i = ts.indexOf(at.task);
  const step = (t, text) => t ? `<a class="btn" href="${esc(hrefTo({task: t.task_id}))}" title="${esc(t.task_id)}">${text}</a>` : `<span class="btn" aria-disabled="true">${text}</span>`;
  const chip = m => { const on = m.config === tree.config;
    return `<a class="mchip${on ? " on" : ""}" href="${esc(hrefTo({config: m.config}))}" title="config ${esc(m.config)}"${on ? ` aria-current="true"` : ""}>${esc(m.label)}${cfgIcons(m.config)}${effTag(m.config, m.label)} ${badge(m, d.graded_suite)}</a>`; };
  const shown = d.models.filter(m => m.status !== "archived" || m.config === tree.config), archived = d.models.filter(m => !shown.includes(m));
  return `<div class="rhead">${crumbs()}<span class="qacts">${step(ts[i - 1], "‹ Previous")}${step(ts[i + 1], "Next ›")}</span></div>
    ${card(esc(d.title), questionHtml(d.question, "question"))}
    ${card("Every model variant on this task", `<div class="chips">${shown.map(chip).join("")}</div>${archived.length ? more("archived", `${plural(archived.length, "archived config")}`, `<div class="chips">${archived.map(chip).join("")}</div>`) : ""}`, "margin-top:16px")}
    ${tree.config ? `<div class="reps">${d.reps.map(repCard).join("")}</div>${earlierHtml(d.earlier)}` : `<p class="muted">Select a model variant to read its answers.</p>`}`;
}

/* ---- drawing and loading ---- */
function modelSelect() {
  const list = [...tree.configs];
  if (tree.config && !list.some(c => c.config === tree.config)) list.push({config: tree.config, label: tree.config, status: ""});
  const twice = c => list.filter(x => x.label === c.label && (x.status === "archived") === (c.status === "archived")).length > 1;
  const opt = c => `<option value="${esc(c.config)}" ${c.config === tree.config ? "selected" : ""}>${esc(c.label)}${twice(c) ? ` · ${esc(c.config)}` : ""}</option>`;
  const old = list.filter(c => c.status === "archived");
  $("#results-model").innerHTML = `<option value="">Select a model variant…</option>${list.filter(c => !old.includes(c)).map(opt).join("")}${old.length ? `<optgroup label="Archived">${old.map(opt).join("")}</optgroup>` : ""}`;
}

/** draw what is loaded; only what changed, so a refresh keeps the scroll position and what was opened */
function draw() {
  const place = [at.top?.name, at.suite?.name, at.task?.task_id];
  const tk = JSON.stringify([tree, place, onlyOpen, [...folds]]), pk = JSON.stringify([page, tree, place, onlyOpen, [...full], [...read.keys()]]);
  if (tk !== treeKey) {
    treeKey = tk;
    modelSelect();
    keepScroll($("#results"), "#results-tree", () => { $("#results-tree").innerHTML = treeHtml(); });
  }
  if (pk !== pageKey) {
    pageKey = pk;
    const root = $("#results-body"), open = new Set([...root.querySelectorAll("details[open]")].map(e => e.dataset.k));
    keepScroll(root, ".hs, .txt", () => {
      root.innerHTML = at.task ? taskPage() : scopePage();
      root.querySelectorAll("details").forEach(e => { e.open = open.has(e.dataset.k); });
    });
  }
}

function address() {
  if (location.hash === "#results" && lastHash) history.replaceState(null, "", lastHash);   // back to where you were
  const [path, query] = location.hash.slice(1).split("?");
  return {parts: path.split("/").slice(1).filter(Boolean).map(decodeURIComponent), config: new URLSearchParams(query || "").get("config")};
}

const getTree = config => get("/api/results" + (config ? "?config=" + encodeURIComponent(config) : ""));

export async function loadResults() {
  const g = ++gen, {parts, config} = address(), kept = localStorage.getItem(KEPT);
  let t;
  try {
    t = await getTree(config || kept);
  } catch (e) {
    if (!(e instanceof ApiError) || e.status !== 404 || config) throw e;
    localStorage.removeItem(KEPT);   // the config kept from an earlier visit is gone
    t = await getTree(null);
  }
  if (g !== gen) return;
  const before = at && [at.top?.name, at.suite?.name, at.task?.task_id].join("/");
  tree = t;
  try {
    at = resolve(parts);
    const s = at.suite || at.top, q = tree.config ? "&config=" + encodeURIComponent(tree.config) : "";
    const p = at.task ? await get(`/api/results/task?suite=${encodeURIComponent(at.suite.name)}&task=${encodeURIComponent(at.task.task_id)}${q}`)
      : s ? await get("/api/leaderboard?questions=all&suite=" + encodeURIComponent(s.name)) : null;
    if (g !== gen) return;
    page = p;
  } catch (e) {
    if (g === gen) { $("#results-body").innerHTML = ""; pageKey = ""; }
    throw e;
  }
  if (tree.config) localStorage.setItem(KEPT, tree.config);
  lastHash = location.hash;
  const moved = before !== [at.top?.name, at.suite?.name, at.task?.task_id].join("/");
  if (moved) { full.clear(); read.clear(); $("#results-body").innerHTML = ""; pageKey = ""; }
  draw();
  if (moved && before != null && $("#results-body").getBoundingClientRect().top < 0) window.scrollTo(0, 0);
}

export function initResults(reload) {
  const root = $("#results");
  $("#results-model").addEventListener("change", e => {
    if (!e.target.value) localStorage.removeItem(KEPT);
    read.clear();
    const next = hrefTo({config: e.target.value || null});
    if (next === location.hash) reload(); else location.hash = next;
  });
  $("#results-open").addEventListener("change", e => { onlyOpen = e.target.checked; draw(); });
  root.addEventListener("click", async e => {
    const f = e.target.closest("button[data-fold]"), m = e.target.closest("button[data-full]"), r = e.target.closest("button[data-read]");
    if (f) { folds.set(f.dataset.fold, f.getAttribute("aria-expanded") !== "true"); draw(); }
    if (m) { full.has(m.dataset.full) ? full.delete(m.dataset.full) : full.add(m.dataset.full); draw(); }
    if (r) {
      const id = +r.dataset.read;
      if (read.has(id)) { read.delete(id); draw(); return; }
      const g = gen, a = await get("/api/results/answer?id=" + id);
      if (at.task?.task_id === a.task_id && tree.config === a.config && g <= gen) { read.set(id, a); draw(); }
    }
  });
}
