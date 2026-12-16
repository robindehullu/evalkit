/* The "All benchmarks combined" board.
   A task counts only if every selected model variant that can take it has a graded answer to it (same task, same
   generation settings), so no model is helped or hurt by what it has not run yet. A task a model cannot take (an image
   without vision, a prompt larger than its context) is n/a for that model only: it leaves that model's score and still
   counts for the others. Score = mean over categories (each category weighs the same, so 34 short tasks do not drown 14
   hard ones) or plain mean over tasks.
   NOTE: unlike every other number on the pages, these scores are computed here from /api/overall (per-task scores from the
   benchmark_* views), because the comparison depends on which models and suites the person ticks. Moving that rule into
   evalkit (a view or a function the API calls) is open: RECON follow-up 4.8, "left open". */
import {hbars, heat, scatter} from "./charts.js";
import {$, card, keepScroll} from "./dom.js";
import {dur, esc, fmt, pct} from "./format.js";
import {COLUMN} from "./labels.js";
import {state, xsel} from "./boardstate.js";
import {DAG, archTag, dagNote, impTag, incTag, modelCell, naCell, oodTag, supTags} from "./model.js";
import {suiteName} from "./names.js";
import {header, nextSort, onSort, sortRows} from "./table.js";

let OV = null, selS = null, selC = null, autoS = true, autoC = true, weight = "category", view = "all", head = "", sort = {key: "score", dir: -1}, shownNow = {cfgs: [], graded: [], full: () => true, cols: []};

const VIEWS = {
  all: ["All tasks each model supports", "Every model is scored on all shared tasks it can take; what it cannot take is n/a and not in its score. Scores of models marked † cover fewer tasks: for a strictly equal comparison pick “Only tasks every model supports”."],
  core: ["Only tasks every model supports", "Without vision and long-context tasks, so all models are scored on exactly the same tasks."],
  full: ["Only models that support everything", "Models without vision or long context are left out; the rest are scored on all tasks."],
  vision: ["Vision", "Only tasks with an image, only models that can see."],
  long_context: ["Long context", "Only tasks with a very long prompt, only models whose context fits them."],
};
const can = (i, c) => !(i.na || {})[c], kindView = () => view === "vision" || view === "long_context";
const inView = i => view === "core" ? !i.kinds.length : kindView() ? i.kinds.includes(view) : true;
const canView = c => { const m = OV.configs[c].missing || {}; return view === "full" ? !Object.keys(m).length : kindView() ? !m[view] : true; };
const ovPool = () => OV.items.filter(i => inView(i) && i.suites.some(s => selS.has(s)));
/** answered by every one of these models that can take it, and by at least one */
const sharedBy = (i, cs) => { let n = 0; for (const c of cs) { if (i.scores[c] != null) n++; else if (can(i, c)) return 0; } return n; };
/** answers of a config that are out of date in the ticked suites (the sum of the suites' leaderboard numbers) */
const oldIn = c => Object.entries(OV.configs[c].out_of_date || {}).reduce((n, [s, k]) => n + (selS.has(s) ? k : 0), 0);
const visible = c => canView(c) && OV.configs[c].status !== "test" && (state.showArchived || OV.configs[c].status !== "archived");

/** the model variant of a config; with the config's name too when two shown configs share a label */
function nameOf(c) {
  const label = OV.configs[c].label || c, same = Object.keys(OV.configs).filter(x => visible(x) && (OV.configs[x].label || x) === label);
  return same.length > 1 ? `${label} · ${c}` : label;
}

/** the widest fair comparison: the set of models with the most scores on shared tasks (models × tasks); every subset is tried up to 14 models, beyond that models with the least coverage are dropped first */
function bestSet() {
  const cs = Object.keys(OV.configs).filter(c => canView(c) && !["archived", "test"].includes(OV.configs[c].status)), pool = ovPool();
  const val = sub => sub.length < 2 ? 0 : pool.reduce((a, i) => a + sharedBy(i, sub), 0);
  let best = cs, bv = val(cs);
  if (cs.length <= 14) {
    for (let m = 1; m < 1 << cs.length; m++) {
      const sub = cs.filter((c, i) => m >> i & 1), v = val(sub);
      if (v > bv || (v === bv && sub.length > best.length)) { bv = v; best = sub; }
    }
  } else {
    const cov = c => pool.filter(i => i.scores[c] != null).length;
    let cur = [...cs].sort((a, b) => cov(b) - cov(a));
    while (cur.length > 2) { cur = cur.slice(0, -1); const v = val(cur); if (v > bv) { bv = v; best = cur; } }
  }
  return new Set(best);
}

/** a task needs as many graded reps as the most any ticked suite holding it asks for */
const need = i => Math.max(1, ...i.suites.filter(s => selS.has(s)).map(s => i.reps[s] || 1));
const got = (i, c) => (i.graded[c] || []).filter(r => r <= need(i)).length;

export function loadCombined(overall, suiteSel) {
  OV = overall;
  head = suiteSel;
  OV.items.forEach(i => i.kinds = i.kinds || []);
  const graded = OV.suites.filter(s => OV.items.some(i => i.suites.includes(s.name) && Object.keys(i.scores).length));
  if (autoS || !selS) selS = new Set(graded.map(s => s.name));
  if (autoC || !selC) selC = bestSet();
  drawCombined(suiteSel);
}

export function drawCombined(suiteSel) {
  head = suiteSel || head;
  const graded = OV.suites.filter(s => OV.items.some(i => i.suites.includes(s.name) && Object.keys(i.scores).length));
  const cfgs = Object.keys(OV.configs).filter(visible).sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
  const nArch = Object.keys(OV.configs).filter(c => OV.configs[c].status === "archived").length, C_ = [...selC].filter(c => cfgs.includes(c));
  const pool = ovPool(), common = pool.filter(i => sharedBy(i, C_));
  const nobody = pool.filter(i => !Object.keys(i.scores).length).length, naWhy = (c, k) => (common.find(i => i.category === k && !can(i, c)) || {na: {}}).na[c];
  const cats = [...new Set(common.map(i => i.category))].sort();
  const res = C_.map(c => {
    const by = {}, mine = common.filter(i => can(i, c)), own = pool.filter(i => can(i, c));
    mine.forEach(i => (by[i.category] = by[i.category] || []).push(i.scores[c]));
    const catm = Object.fromEntries(Object.entries(by).map(([k, v]) => [k, v.reduce((a, b) => a + b, 0) / v.length]));
    const sc = !mine.length ? null : weight === "category" ? Object.values(catm).reduce((a, b) => a + b, 0) / Object.keys(catm).length : mine.reduce((a, i) => a + i.scores[c], 0) / mine.length;
    const n = mine.length || 1;
    return {c, sc, catm, wall: mine.reduce((a, i) => a + (i.wall[c] || 0), 0) / n, tok: mine.reduce((a, i) => a + (i.tokens[c] || 0), 0) / n, n: mine.length, of: own.length,
      needAll: own.reduce((a, i) => a + need(i), 0), done: own.filter(i => got(i, c) >= need(i)).length, reps: own.reduce((a, i) => a + got(i, c), 0)};
  });
  const covOf = (c, s) => (OV.coverage[c] || {})[s], full = c => [...selS].every(s => covOf(c, s) === "na" || covOf(c, s) >= 1);
  const dag = r => r.n < common.length ? DAG : "";
  const naNote = dagNote(res.filter(r => r.sc != null && dag(r)).map(r => `${nameOf(r.c)}: ${r.n} of ${common.length} tasks (${[...new Set(common.filter(i => !can(i, r.c)).map(i => i.na[r.c]))].join(", ")})`));
  const cols = [{key: "model", label: COLUMN.model[0], value: r => nameOf(r.c), tip: COLUMN.model[1]}, {key: "score", label: COLUMN.score[0], num: true, value: r => r.sc},
    ...cats.map(k => ({key: "cat:" + k, label: esc(k), num: true, value: r => r.catm[k]})),
    {key: "wall", label: COLUMN.wall[0], num: true, value: r => r.wall}, {key: "tokens", label: COLUMN.tokens[0], num: true, value: r => r.tok},
    {key: "tps", label: COLUMN.tps[0], num: true, value: r => OV.configs[r.c].tps},
    {key: "answered", label: "answered", num: true, value: r => r.done, tip: "Tasks with every rep graded / tasks it supports in the ticked suites."}];
  if (!cols.some(c => c.key === sort.key)) sort = {key: "score", dir: -1};
  const R = sortRows(res, cols, sort), btn = (id, cls, text) => `<button id="${id}" class="pill ${cls}" type="button" style="border:0;cursor:pointer;padding:6px 12px">${text}</button>`;
  let h = `<div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:14px">${head}
    <label class="muted" for="viewsel">Compare:</label><select id="viewsel">${Object.entries(VIEWS).map(([k, [l, d]]) => `<option value="${k}" title="${esc(d)}" ${k === view ? "selected" : ""}>${l}</option>`).join("")}</select>
    <label class="muted" for="wsel">Weight:</label><select id="wsel"><option value="category" ${weight === "category" ? "selected" : ""}>each category equal</option><option value="task" ${weight === "task" ? "selected" : ""}>each task equal</option></select>
    ${btn("dropinc", "done", "Keep only models with every ticked suite complete")}${btn("best", "running", "Widest fair comparison")}${btn("selall", "done", "Tick all")}${nArch ? btn("arch2", "done", `${state.showArchived ? "Hide" : "Show"} ${nArch} archived config${nArch > 1 ? "s" : ""}`) : ""}</div>
    <div class="card kpi" style="margin-bottom:16px"><div class="v">${C_.length} models · ${common.length} shared tasks</div><div class="s">out of ${pool.length} tasks in the ticked suites${nobody ? ` (${nobody} not answered by any model yet)` : ""}. ${VIEWS[view][1]} A task counts once every ticked model that supports it has answered it; untick models or suites to widen the comparison.</div></div>`;
  if (!common.length) h += `<p class="err" role="alert">The ticked models share no graded tasks. Untick models with low coverage or use the button above.</p>`;
  const unit = state.xmetric;
  h += `<div class="grid g2">${card("Combined score", hbars(res.filter(r => r.sc != null).sort((a, b) => b.sc - a.sc).map(r => ({k: dag(r) + nameOf(r.c), v: r.sc})), {max: 1, fmtv: pct, color: (i, it) => heat(it.v).replace("--h1", "--green")}) + naNote)}
    ${card("Quality vs speed, on the shared tasks" + xsel(), scatter(res.filter(r => r.sc != null).map(r => ({k: nameOf(r.c), y: r.sc, x: {time: r.wall, solved: r.sc ? r.wall / r.sc : null, tokens: r.tok, tps: OV.configs[r.c].tps}[state.xmetric]})),
      state.xmetric, v => ["time", "solved"].includes(unit) ? dur(v) : fmt(v)))}</div>`;
  h += card("Combined leaderboard", `<div class="hs"><table class="heat" data-table="combined"><tr>${header(cols, sort, "combined")}</tr>
    ${R.map((r, i) => `<tr><td style="text-align:left">${modelCell(`<b>${i + 1}.</b>`, r.c, nameOf(r.c), `${supTags(OV.configs[r.c].missing)}${impTag(OV.configs[r.c].imported)}${OV.configs[r.c].status === "archived" ? archTag() : ""}${oodTag(oldIn(r.c))}`)}</td>
      <td style="background:${heat(r.sc)}"><b>${pct(r.sc)}</b></td>
      ${cats.map(k => r.catm[k] == null && naWhy(r.c, k) ? naCell(naWhy(r.c, k)) : `<td style="background:${heat(r.catm[k])}">${pct(r.catm[k])}</td>`).join("")}
      <td>${dur(r.wall)}</td><td>${fmt(r.tok)}</td><td>${fmt(OV.configs[r.c].tps, 1)}</td><td class="muted" title="${r.reps}/${r.needAll} answers graded (tasks × reps)${r.of < pool.length ? `; ${pool.length - r.of} more tasks are n/a for this model` : ""}">${r.done}/${r.of}</td></tr>`).join("")}</table></div>`, "margin-top:16px");
  h += card("Coverage: share of each suite's answers (tasks × reps) that are graded (tick to include)", `<div class="hs"><table class="heat"><tr><th style="text-align:left">model variant \\ suite</th>
    ${graded.map(s => `<th><label title="suite ${esc(s.name)}"><input type="checkbox" data-s="${esc(s.name)}" ${selS.has(s.name) ? "checked" : ""}> ${esc(suiteName(s.name))}</label></th>`).join("")}</tr>
    ${cfgs.map(c => `<tr><td style="text-align:left">${modelCell(`<input type="checkbox" data-c="${esc(c)}" aria-label="Include ${esc(nameOf(c))}" ${selC.has(c) ? "checked" : ""}>`, c, nameOf(c), supTags(OV.configs[c].missing) + (full(c) ? "" : incTag()))}</td>
      ${graded.map(s => { const v = covOf(c, s.name); return v === "na" ? naCell("none of this suite's tasks fit this model") : `<td style="background:${v == null ? "var(--h0)" : heat(v)};opacity:${selS.has(s.name) && selC.has(c) ? 1 : .45}">${v == null ? "–" : pct(v)}</td>`; }).join("")}</tr>`).join("")}</table></div>`, "margin-top:16px");
  shownNow = {cfgs, graded, full, cols};
  keepScroll($("#board-body"), ".hs", () => { $("#board-body").innerHTML = h; });
}

/** the controls of the combined board; `redraw` draws it again after a change */
export function wireCombined(root, redraw) {
  root.addEventListener("change", e => {
    const t = e.target;
    if (t.id === "wsel") { weight = t.value; redraw(); }
    else if (t.id === "viewsel") { view = t.value; if (autoC) selC = bestSet(); redraw(); }
    else if (t.dataset.s != null) { t.checked ? selS.add(t.dataset.s) : selS.delete(t.dataset.s); autoS = false; redraw(); }
    else if (t.dataset.c != null) { t.checked ? selC.add(t.dataset.c) : selC.delete(t.dataset.c); autoC = false; redraw(); }
  });
  root.addEventListener("click", e => {
    const id = e.target.closest("button")?.id, w = shownNow;
    if (id === "dropinc") { selC = new Set(w.cfgs.filter(w.full)); autoC = false; redraw(); }
    else if (id === "best") { selC = bestSet(); autoC = true; redraw(); }
    else if (id === "arch2") { state.showArchived = !state.showArchived; redraw(); }
    else if (id === "selall") { selC = new Set(w.cfgs); selS = new Set(w.graded.map(s => s.name)); autoC = false; autoS = true; redraw(); }
  });
  onSort(root, "combined", key => { sort = nextSort(sort, key, shownNow.cols); redraw(); });
}
