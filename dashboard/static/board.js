/* The Leaderboards tab. One row per model variant (the configs with the same `head`), sorted by what it shows; the configs of a variant
   are a drill-down. Numbers are the rows of /api/leaderboard (the leaderboard views); a variant row shows the numbers of
   its headline config (variant_rank 1, chosen by the leaderboard_variant view), never an average of its configs.
   "Shared tasks, all suites" is combined.js. The page redraws from the last answer of the server, so sorting, folding and
   the chart's axis do not ask again. */
import {get} from "./api.js";
import {heat, scatter, wireScatter} from "./charts.js";
import {curves, restoreCurves, wireCurves} from "./curves.js";
import {$, card, clearError, keepScroll, showError} from "./dom.js";
import {dt, dur, esc, fmt, pct} from "./format.js";
import {COLUMN} from "./labels.js";
import {archTag, buildsTag, impTag, modelCell, naCell, oodTag, retTag, barState, cfgIcons, effTag, groupCells} from "./model.js";
import {shared, suiteName, suiteOf} from "./names.js";
import {resultsHref} from "./results.js";
import {header, nextSort, onSort, sortRows} from "./table.js";
import {ALL, capSwitches, seconds, state, switchCap, withinColumn, xsel} from "./boardstate.js";
import {combinedBoard, drawCombined, leaveCombined, loadCombined, sortCombined, wireCombined} from "./combined.js";

let sort = {key: "score", dir: -1}, last = null, gen = 0, busy = false;
const open = new Set();   // variants whose configs are shown, by their headline config

/** rows grouped by model variant (the config that heads it): [{id, label, rows (headline config first), head}] */
export function variants(rows) {
  const by = new Map();
  for (const r of rows) {
    if (!by.has(r.head)) by.set(r.head, []);
    by.get(r.head).push(r);
  }
  return [...by].map(([id, rs]) => {
    rs.sort((a, b) => a.variant_rank - b.variant_rank);
    return {id, label: rs[0].label, rows: rs, head: rs[0]};
  });
}

const COLS = [
  ["model", v => v.label, false], ["score", v => v.head.score, true], ["pass", v => v.head.pass, true],
  ["task_duration_s", v => v.head.task_duration_s, true], ["tps", v => v.head.tps, true], ["tokens", v => v.head.tokens, true],
  ["vram_gib", v => v.head.vram_gib, true], ["energy_j", v => v.head.energy_j, true], ["answers", v => v.head.answers, true],
  ["last", v => v.head.last, true], ["engine", v => v.head.engine, false],
].map(([key, value, num]) => ({key, label: COLUMN[key][0], tip: COLUMN[key][1], num, value, right: key === "last" ? false : num}));

/** the columns shown: with a limit set, also the score within it */
const columns = () => [...COLS.slice(0, 2), ...withinColumn(v => last.d.over_duration.scores[v.head.config]), ...COLS.slice(2)];

const numbers = r => `<td class="n">${pct(r.score)}</td>${state.within ? `<td class="n">${pct(last.d.over_duration.scores[r.config])}</td>` : ""}<td class="n">${pct(r.pass)}</td><td class="n">${dur(r.task_duration_s)}</td><td class="n">${fmt(r.tps, 1)}</td>
  <td class="n">${fmt(r.tokens)}</td><td class="n">${r.vram_gib == null ? "–" : fmt(r.vram_gib, 1)}</td><td class="n">${fmt(r.energy_j)}</td>
  <td class="n" ${r.answers < r.expected ? `style="color:var(--warn)" title="${r.expected - r.answers} answers still missing"` : ""}>${r.answers}/${r.expected}</td>
  <td class="muted">${dt(r.last)}</td><td class="muted">${esc(r.engine || "")}</td>`;

const labelsOf = r => `${r.retired ? retTag() : ""}${r.status === "archived" ? archTag() : ""}${impTag(r.imported, r.imported_answers)}${oodTag(r.out_of_date)}${buildsTag(r.builds)}`;

function tableRows(vs) {
  return vs.map((v, i) => {
    const r = v.head, many = v.rows.length > 1, isOpen = open.has(v.id);
    const lead = `${many ? `<button class="fold" type="button" data-fold="${esc(v.id)}" aria-expanded="${isOpen}" aria-label="${v.rows.length} configs of ${esc(v.label)}"></button>` : `<span style="width:16px;display:inline-block"></span>`}<b>${i + 1}.</b>`;
    const sub = many && isOpen ? v.rows.map(c => `<tr class="sub"><td><span title="config ${esc(c.config)}">${esc(c.config)}</span>${cfgIcons(c.config)}${effTag(c.config)} ${c.status ? `<span class="tag">${esc(c.status)}</span>` : ""}${labelsOf(c)}</td>${numbers(c)}</tr>`).join("") : "";
    return `<tr><td>${modelCell(lead, r.config, v.label + (many ? ` (${v.rows.length} configs)` : ""), effTag(r.config) + labelsOf(r), resultsHref({scope: state.suite, config: r.config}))}</td>${numbers(r)}</tr>${sub}`;
  }).join("");
}

/** answers are missing or wait for a score: its score may change, and it cannot take the lead (dashboard/server.py) */
const isPartial = r => r.answers < r.expected || r.unscored.judge + r.unscored.grader > 0;

function suiteSelect() {
  const opt = s => `<option ${s.name === state.suite ? "selected" : ""} value="${esc(s.name)}" title="suite ${esc(s.name)}">${esc(suiteName(s.name))} (${s.collection ? `collection of ${s.collection.length} suites, ${s.n_tasks} tasks` : `${s.n_tasks} tasks × ${s.reps}`})</option>`;
  return `<label class="sr-only" for="suitesel">Suite</label><select id="suitesel"><option value="${ALL}" ${state.suite === ALL ? "selected" : ""}>★ Shared tasks, all suites</option>${shared.suites.map(opt).join("")}</select>`;
}

function draw() {
  const {d, head} = last, desc = suiteOf(state.suite)?.description || "";
  const nArch = d.rows.filter(r => r.status === "archived").length;
  const vs = variants(d.rows.filter(r => state.showArchived || r.status !== "archived"));
  const cols = columns(), over = d.over_duration;
  if (!cols.some(c => c.key === sort.key)) sort = {key: "score", dir: -1};
  const R = sortRows(vs, cols, sort), heads = vs.map(v => v.head);
  const point = r => ({k: r.label, m: r.model, y: r.score, config: r.config, curve: over.curves[r.config], within: over.scores[r.config], partial: isPartial(r), x: {tokens: r.tokens, tps: r.tps}[state.xmetric], ...barState(r.config, {outdated: r.out_of_date,
    incomplete: isPartial(r)})});
  const points = heads.filter(r => r.score != null).map(point);
  let h = `<div style="display:flex;gap:12px;align-items:center;margin-bottom:14px;flex-wrap:wrap">${head}${capSwitches(d)}<span class="muted">${esc(desc)}</span>${nArch ? `<button id="arch" class="pill done" type="button" style="border:0;cursor:pointer;padding:6px 12px">${state.showArchived ? "Hide" : "Show"} ${nArch} archived config${nArch > 1 ? "s" : ""}</button>` : ""}</div>
    ${card("Quality vs speed" + xsel(), ["curve", "settings"].includes(state.xmetric) ? curves(points, state.showArchived ? over.leads_archived : over.leads, state.within) : scatter(points, state.xmetric, fmt))}
    ${card("Leaderboard", `<div class="hs"><table data-table="leaderboard"><tr>${header(cols, sort, "leaderboard")}</tr>${tableRows(R)}</table></div>`, "margin-top:16px")}`;
  if (d.groups.length > 1) {
    const cs = heads.filter(r => d.heat[r.config]);
    h += card("Score by category", `<div class="hs"><table class="heat"><tr><th>${COLUMN.model[0]}</th>${d.groups.map(g => `<th title="${esc(g.text)}">${esc(g.name)}</th>`).join("")}</tr>
      ${cs.map(r => `<tr><td style="text-align:left" title="config ${esc(r.config)}">${esc(r.label)}${cfgIcons(r.config)}${effTag(r.config)}</td>${groupCells(d.groups, d.group_heat[r.config], d.na_groups[r.config], d.heat[r.config])}</tr>`).join("")}</table></div>`, "margin-top:16px");
  }
  h += card("Per task (hardest first)", `<div class="hs"><table class="heat"><tr><th>task</th><th>mean</th>${heads.map(r => `<th title="config ${esc(r.config)}">${esc(r.label)}${cfgIcons(r.config)}${effTag(r.config)}</th>`).join("")}</tr>
    ${d.tasks.map(t => `<tr><td style="text-align:left"><a class="plain" href="${esc(resultsHref({scope: state.suite, task: t.task_id}))}">${esc(t.task_id)}</a></td><td>${pct(t.mean)}</td>${heads.map(r => (d.na[r.config] || {})[t.task_id] ? naCell(d.na[r.config][t.task_id]) : `<td style="background:${heat(t.by[r.config])}"><a class="plain" href="${esc(resultsHref({scope: state.suite, task: t.task_id, config: r.config}))}" title="Read its answers">${pct(t.by[r.config])}</a></td>`).join("")}</tr>`).join("")}</table></div>`, "margin-top:16px");
  keepScroll($("#board-body"), ".hs", () => { $("#board-body").innerHTML = h; restoreCurves($("#board-body")); });
}

/** (re)load what the tab shows and draw it */
export async function loadBoard() {
  const g = ++gen;
  if (state.suite !== ALL) leaveCombined();   // a combined answer still on its way must not draw over this suite
  shared.suites = await get("/api/suites");
  if (g !== gen) return;
  if (state.suite === ALL) {
    await loadCombined(suiteSelect(), () => g === gen);
    return;
  }
  const d = await get("/api/leaderboard?suite=" + encodeURIComponent(state.suite) + (state.asked ? "&capabilities=" + state.asked.join(",") : "") + (state.within ? "&within=" + state.within : ""));
  if (g !== gen) return;   // the suite was switched meanwhile
  last = {d, head: suiteSelect()};
  draw();
}

/** answers are graded and saved one by one during a run, so the board refreshes itself while it is open; not while a dropdown or the limit has focus (an open menu would close, typed text would go) */
export async function refreshBoard() {
  if (busy || document.activeElement?.closest?.("#board select, #within")) return;
  busy = true;
  try { await loadBoard(); } finally { busy = false; }
}

export const redraw = () => state.suite === ALL ? drawCombined(suiteSelect()) : draw();

/** the person set or cleared the limit: the tables then sort on the score within it, and back on the score */
function setLimit(input) {
  const s = seconds(input.value);
  input.setAttribute("aria-invalid", s === undefined);
  input.setCustomValidity(s === undefined ? "Write a duration, for example 90s, 5m or 1h." : "");
  if (s === undefined) { input.reportValidity(); return; }
  state.within = s;
  sort = {key: s ? "score_within" : "score", dir: -1};
  sortCombined(sort);
  loadBoard().then(() => clearError("board"), err => showError("board", err));
}

export function initBoard() {
  const root = $("#board");
  root.addEventListener("change", e => {
    if (e.target.id === "suitesel") { state.suite = e.target.value; loadBoard(); }
    else if (e.target.dataset.cap) {
      switchCap((state.suite === ALL ? combinedBoard() : last.d).asked, e.target.dataset.cap, e.target.checked);
      loadBoard().then(() => clearError("board"), err => showError("board", err));
    }
    else if (e.target.id === "within") setLimit(e.target);
    else if (e.target.classList.contains("xsel")) { state.xmetric = e.target.value; redraw(); }
  });
  root.addEventListener("click", e => {
    const f = e.target.closest("button.fold");
    if (f) { open.has(f.dataset.fold) ? open.delete(f.dataset.fold) : open.add(f.dataset.fold); draw(); }
    if (e.target.closest("#arch")) { state.showArchived = !state.showArchived; draw(); }
  });
  onSort(root, "leaderboard", key => { sort = nextSort(sort, key, columns()); draw(); });
  wireScatter(root);
  wireCurves(root);
  wireCombined(root, redraw);
}
