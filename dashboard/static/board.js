/* The Leaderboards tab. One row per model variant (a config's label), sorted by what it shows; the configs of a variant
   are a drill-down. Numbers are the rows of /api/leaderboard (the leaderboard views); a variant row shows the numbers of
   its preferred config (the first by status: preferred, others, archived; then by name), never an average of its configs.
   "All benchmarks combined" is combined.js. The page redraws from the last answer of the server, so sorting, folding and
   the chart's axis do not ask again. */
import {get} from "./api.js";
import {hbars, heat, scatter} from "./charts.js";
import {$, card, keepScroll} from "./dom.js";
import {dt, dur, esc, fmt, pct} from "./format.js";
import {COLUMN, XMETRIC} from "./labels.js";
import {DAG, archTag, dagNote, impTag, modelCell, naCell, oodTag, supTags} from "./model.js";
import {cfgLabel, shared, suiteName, suiteOf} from "./names.js";
import {header, nextSort, onSort, sortRows} from "./table.js";
import {ALL, state, xsel} from "./boardstate.js";
import {drawCombined, loadCombined, wireCombined} from "./combined.js";

let sort = {key: "score", dir: -1}, last = null, gen = 0, busy = false;
const open = new Set();   // variants whose configs are shown

const STATUS_RANK = {preferred: 0, archived: 2};
const rank = r => STATUS_RANK[r.status] ?? 1;

/** rows grouped by label: [{label, rows (preferred config first), head}] */
export function variants(rows) {
  const by = new Map();
  for (const r of rows) {
    if (!by.has(r.label)) by.set(r.label, []);
    by.get(r.label).push(r);
  }
  return [...by].map(([label, rs]) => {
    rs.sort((a, b) => rank(a) - rank(b) || a.config.localeCompare(b.config));
    return {label, rows: rs, head: rs[0]};
  });
}

const COLS = [
  ["model", v => v.label, false], ["score", v => v.head.score, true], ["pass", v => v.head.pass, true],
  ["wall", v => v.head.wall, true], ["tps", v => v.head.tps, true], ["tokens", v => v.head.tokens, true],
  ["vram_gib", v => v.head.vram_gib, true], ["energy_j", v => v.head.energy_j, true], ["answers", v => v.head.answers, true],
  ["last", v => v.head.last, true], ["engine", v => v.head.engine, false],
].map(([key, value, num]) => ({key, label: COLUMN[key][0], tip: COLUMN[key][1], num, value, right: key === "last" ? false : num}));

const numbers = r => `<td class="n">${pct(r.score)}</td><td class="n">${pct(r.pass)}</td><td class="n">${dur(r.wall)}</td><td class="n">${fmt(r.tps, 1)}</td>
  <td class="n">${fmt(r.tokens)}</td><td class="n">${r.vram_gib == null ? "–" : fmt(r.vram_gib, 1)}</td><td class="n">${fmt(r.energy_j)}</td>
  <td class="n" ${r.answers < r.expected ? `style="color:var(--warn)" title="${r.expected - r.answers} answers still missing"` : ""}>${r.answers}/${r.expected}</td>
  <td class="muted">${dt(r.last)}</td><td class="muted">${esc(r.engine || "")}</td>`;

const labelsOf = r => `${r.status === "archived" ? archTag() : ""}${supTags(r.missing)}${impTag(r.imported, r.imported_answers)}${oodTag(r.out_of_date)}`;

function tableRows(vs) {
  return vs.map((v, i) => {
    const r = v.head, many = v.rows.length > 1, isOpen = open.has(v.label);
    const lead = `${many ? `<button class="fold" type="button" data-fold="${esc(v.label)}" aria-expanded="${isOpen}" aria-label="${v.rows.length} configs of ${esc(v.label)}"></button>` : `<span style="width:16px;display:inline-block"></span>`}<b>${i + 1}.</b>`;
    const sub = many && isOpen ? v.rows.map(c => `<tr class="sub"><td><span title="config ${esc(c.config)}">${esc(c.config)}</span> ${c.status ? `<span class="tag">${esc(c.status)}</span>` : ""}${labelsOf(c)}</td>${numbers(c)}</tr>`).join("") : "";
    return `<tr><td>${modelCell(lead, r.config, v.label + (many ? ` (${v.rows.length} configs)` : ""), labelsOf(r))}</td>${numbers(r)}</tr>${sub}`;
  }).join("");
}

function suiteSelect() {
  const opt = s => `<option ${s.name === state.suite ? "selected" : ""} value="${esc(s.name)}" title="suite ${esc(s.name)}">${esc(suiteName(s.name))} (${s.collection ? `collection of ${s.collection.length} suites, ${s.n_tasks} tasks` : `${s.n_tasks} tasks × ${s.reps}`})</option>`;
  return `<label class="sr-only" for="suitesel">Suite</label><select id="suitesel"><option value="${ALL}" ${state.suite === ALL ? "selected" : ""}>★ All benchmarks combined</option>${shared.suites.map(opt).join("")}</select>`;
}

function draw() {
  const {d, head} = last, desc = suiteOf(state.suite)?.description || "";
  const shown = d.rows.filter(r => r.status !== "test"), nArch = shown.filter(r => r.status === "archived").length;
  const vs = variants(shown.filter(r => state.showArchived || r.status !== "archived"));
  const vis = new Set(shown.map(r => r.config));
  const R = sortRows(vs, COLS, sort), heads = vs.map(v => v.head);
  const dag = r => Object.keys(d.na[r.config] || {}).length ? DAG : "";
  const naNote = dagNote(R.filter(v => dag(v.head)).map(v => `${v.label} (${[...new Set(Object.values(d.na[v.head.config]))].join(", ")})`));
  const cannot = Object.keys(d.na).filter(c => !vis.has(c) && Object.keys(d.na[c]).length >= d.n_tasks && !["test", "archived"].includes(shared.labels[c]?.status ?? "test"));
  const scatterPts = heads.filter(r => r.score != null).map(r => ({k: r.label, y: r.score, x: {time: r.wall, solved: r.score ? r.wall / r.score : null, tokens: r.tokens, tps: r.tps}[state.xmetric]}));
  const unit = XMETRIC[state.xmetric].unit;
  let h = `<div style="display:flex;gap:12px;align-items:center;margin-bottom:14px;flex-wrap:wrap">${head}<span class="muted">${esc(desc)}</span>${nArch ? `<button id="arch" class="pill done" type="button" style="border:0;cursor:pointer;padding:6px 12px">${state.showArchived ? "Hide" : "Show"} ${nArch} archived config${nArch > 1 ? "s" : ""}</button>` : ""}</div>
    ${cannot.length ? `<p class="muted" style="margin:-4px 0 14px">Not listed, cannot take this suite: ${cannot.map(c => `${esc(cfgLabel(c))} (${esc(Object.values(d.na[c])[0])})`).join(" · ")}</p>` : ""}
    <div class="grid g2">${card("Score", hbars(heads.filter(r => r.score != null).sort((a, b) => b.score - a.score).map(r => ({k: dag(r) + r.label, v: r.score})), {max: 1, fmtv: pct, color: (i, it) => heat(it.v).replace("--h1", "--green")}) + naNote)}
    ${card("Quality vs speed" + xsel(), scatter(scatterPts, state.xmetric, v => unit === "seconds" ? dur(v) : fmt(v)))}</div>
    ${card("Leaderboard", `<div class="hs"><table data-table="leaderboard"><tr>${header(COLS, sort, "leaderboard")}</tr>${tableRows(R)}</table></div>`, "margin-top:16px")}`;
  if (d.categories.length > 1) {
    const cs = heads.filter(r => d.heat[r.config]);
    h += card("Score by category", `<div class="hs"><table class="heat"><tr><th>${COLUMN.model[0]}</th>${d.categories.map(c => `<th>${esc(c)}</th>`).join("")}</tr>
      ${cs.map(r => `<tr><td style="text-align:left" title="config ${esc(r.config)}">${esc(r.label)}</td>${d.categories.map(k => {
        const v = d.heat[r.config][k], w = v == null && Object.entries(d.na[r.config] || {}).find(([t]) => d.task_categories[t] === k);
        return w ? naCell(w[1]) : `<td style="background:${heat(v)}">${pct(v)}</td>`;
      }).join("")}</tr>`).join("")}</table></div>`, "margin-top:16px");
  }
  h += card("Per task (hardest first)", `<div class="hs"><table class="heat"><tr><th>task</th><th>mean</th>${heads.map(r => `<th title="config ${esc(r.config)}">${esc(r.label)}</th>`).join("")}</tr>
    ${d.tasks.map(t => `<tr><td style="text-align:left">${esc(t.task_id)}</td><td>${pct(t.mean)}</td>${heads.map(r => (d.na[r.config] || {})[t.task_id] ? naCell(d.na[r.config][t.task_id]) : `<td style="background:${heat(t.by[r.config])}">${pct(t.by[r.config])}</td>`).join("")}</tr>`).join("")}</table></div>`, "margin-top:16px");
  keepScroll($("#board-body"), ".hs", () => { $("#board-body").innerHTML = h; });
}

/** (re)load what the tab shows and draw it */
export async function loadBoard() {
  const g = ++gen;
  shared.suites = await get("/api/suites");
  if (g !== gen) return;
  if (state.suite === ALL) {
    const overall = await get("/api/overall");
    if (g === gen) loadCombined(overall, suiteSelect());
    return;
  }
  const d = await get("/api/leaderboard?suite=" + encodeURIComponent(state.suite));
  if (g !== gen) return;   // the suite was switched meanwhile
  last = {d, head: suiteSelect()};
  draw();
}

/** answers are graded and saved one by one during a run, so the board refreshes itself while it is open; not while a dropdown has focus (an open menu would close) */
export async function refreshBoard() {
  if (busy || document.activeElement?.closest?.("#board select")) return;
  busy = true;
  try { await loadBoard(); } finally { busy = false; }
}

export const redraw = () => state.suite === ALL ? drawCombined(suiteSelect()) : draw();

export function initBoard() {
  const root = $("#board");
  root.addEventListener("change", e => {
    if (e.target.id === "suitesel") { state.suite = e.target.value; loadBoard(); }
    else if (e.target.classList.contains("xsel")) { state.xmetric = e.target.value; redraw(); }
  });
  root.addEventListener("click", e => {
    const f = e.target.closest("button.fold");
    if (f) { open.has(f.dataset.fold) ? open.delete(f.dataset.fold) : open.add(f.dataset.fold); draw(); }
    if (e.target.closest("#arch")) { state.showArchived = !state.showArchived; draw(); }
  });
  onSort(root, "leaderboard", key => { sort = nextSort(sort, key, COLS); draw(); });
  wireCombined(root, redraw);
}
