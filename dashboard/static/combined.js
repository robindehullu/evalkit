/* The "All benchmarks combined" board. The server (/api/combined, evalkit/combined.py) decides which tasks count and
   scores every model on them; this file sends what the person ticked and draws the answer. A task counts only if every
   ticked model that can take it has a graded answer to it, so no model is helped or hurt by what it has not run yet; a
   task a model cannot take is n/a for that model only. Score = mean over categories (each category weighs the same) or
   plain mean over tasks. A selection that is null is the server's choice: every graded suite, the widest fair
   comparison of models. */
import {ApiError, get} from "./api.js";
import {heat, scatter} from "./charts.js";
import {$, card, clearError, keepScroll, showError} from "./dom.js";
import {dur, esc, fmt, groupBy, pct, plural} from "./format.js";
import {COLUMN} from "./labels.js";
import {state, xsel} from "./boardstate.js";
import {archTag, barState, gapLine, impTag, modelCell, naCell, oodTag, supIcons, supTags} from "./model.js";
import {cfgModel, modelFamily, suiteFamily, suiteName} from "./names.js";
import {header, nextSort, onSort, sortRows} from "./table.js";

let R = null, selS = null, selC = null, weight = "category", view = "all", head = "", gen = 0, sort = {key: "score", dir: -1}, shownNow = {cfgs: [], graded: [], cols: []};

const VIEWS = {
  all: ["All tasks each model supports", "Every model is scored on all shared tasks it can take; what it cannot take is n/a and not in its score. For a strictly equal comparison pick “Only tasks every model supports”."],
  core: ["Only tasks every model supports", "Without vision and long-context tasks, so all models are scored on exactly the same tasks."],
  full: ["Only models that support everything", "Models without vision or long context are left out; the rest are scored on all tasks."],
  vision: ["Vision", "Only tasks with an image, only models that can see."],
  long_context: ["Long context", "Only tasks with a very long prompt, only models whose context fits them."],
};

/** the ticks that are still in the lists the server last sent (a config or suite can disappear between two refreshes) */
const keep = (sel, names) => sel && new Set([...sel].filter(x => names.includes(x)));

/** the combined board for what is ticked now, then drawn; the person's ticks are kept, the rest is the server's.
    current: false once the board has been left or asked for again (a late answer is dropped) */
export async function loadCombined(suiteSel, current = () => true) {
  head = suiteSel;
  const g = ++gen, ask = async () => {
    const q = new URLSearchParams({view, weight, archived: state.showArchived ? "1" : "0"});
    if (selS) q.set("suites", [...selS].join(","));
    if (selC) q.set("configs", [...selC].join(","));
    return get("/api/combined?" + q);
  };
  let r;
  try {
    r = await ask();
  } catch (e) {
    if (!(e instanceof ApiError) || e.status !== 400 || (!selS && !selC)) throw e;
    selS = selC = null;   // the ticks name something that is gone: start again from the server's choice
    r = await ask();
  }
  if (g !== gen || !current()) return;   // another request was made, or another board is shown now
  R = r;
  selS = keep(selS, R.suites.map(s => s.name));
  selC = keep(selC, R.configs.map(c => c.config));
  drawCombined(suiteSel);
}

/** the person left this board: an answer still on its way is dropped */
export const leaveCombined = () => { gen++; };

const reload = () => loadCombined(head).then(() => clearError("board"), e => showError("board", e));

/** what is compared, as chips to switch on and off: filled is compared, dashed is left out. A name that suites or models
    share is the label of their row, so a chip says only what differs. Complete is the normal case and says nothing:
    only gaps are written out, in orange when they affect the comparison shown (model and suite both ticked) */
function picker(cfgs, suites) {
  const on = new Set(suites.filter(s => s.selected).map(s => s.name)), nOn = cfgs.filter(c => c.selected).length;
  const count = (n, all, word) => n === all ? `all ${plural(all, word)}` : `${n} of ${plural(all, word)}`;
  const chip = (attr, checked, text, tip, warn) => `<label class="chip${warn ? " warn" : ""}" title="${esc(tip)}"><input class="sr-only" type="checkbox" ${attr} ${checked ? "checked" : ""}>${text}</label>`;
  const row = (label, chips, notes = "") => `<div class="pickrow"><div class="fam">${esc(label)}</div><div><div class="chips">${chips}</div>${notes}</div></div>`;
  const matters = (c, g) => c.selected && on.has(g.suite);
  const suiteRows = groupBy(suites, s => suiteFamily(s.name)).map(([fam, ss]) => row(fam || "other", ss.map(s =>
    chip(`data-s="${esc(s.name)}" aria-label="suite ${esc(s.name)}"`, s.selected, esc(fam ? s.name.slice(fam.length + 1) : s.name), `${s.name}: ${suiteName(s.name)}`)).join("")));
  const modelRows = groupBy(cfgs, c => modelFamily(c.config, c.name)).map(([fam, cs]) => {
    const rest = c => c.name.slice(fam.length).trim() || c.name;
    return row(fam, cs.map(c => chip(`data-c="${esc(c.config)}" aria-label="${esc(c.name)}"`, c.selected, esc(rest(c)) + supIcons(c.missing) + (c.status === "archived" ? archTag() : ""),
      `config ${c.config}`, c.gaps.some(g => matters(c, g)))).join(""),
    cs.filter(c => c.gaps.length).map(c => gapLine(cs.length > 1 ? rest(c) : "", c.gaps, g => matters(c, g))).join(""));
  });
  return `<p class="picksum">Comparing <b>${count(nOn, cfgs.length, "model")}</b> on <b>${count(on.size, suites.length, "suite")}</b>. <span class="muted">Click to add or leave out; <span class="chip key">dashed</span> is left out.</span></p>
    <div class="picker"><div><h4>Models</h4>${modelRows.join("")}</div><div><h4>Suites</h4>${suiteRows.join("")}</div></div>`;
}

export function drawCombined(suiteSel) {
  head = suiteSel || head;
  if (!R) return;
  const graded = R.suites, cfgs = [...R.configs].sort((a, b) => a.name.localeCompare(b.name)), by = Object.fromEntries(R.configs.map(c => [c.config, c]));
  const C_ = R.models, cats = R.categories;
  const point = r => {
    const c = by[r.config];   // tasks are left out only where its score covers fewer than the shared ones
    return {k: r.name, m: cfgModel(r.config), y: r.score,x: {time: r.wall, solved: r.solved, tokens: r.tokens, tps: r.tps}[state.xmetric],
      ...barState({outdated: c.out_of_date, incomplete: !c.complete, leftOut: r.n < R.common ? c.missing : null})};
  };
  const cols = [{key: "model", label: COLUMN.model[0], value: r => r.name, tip: COLUMN.model[1]}, {key: "score", label: COLUMN.score[0], num: true, value: r => r.score},
    ...cats.map(k => ({key: "cat:" + k, label: esc(k), num: true, value: r => r.categories[k]})),
    {key: "wall", label: COLUMN.wall[0], num: true, value: r => r.wall}, {key: "tokens", label: COLUMN.tokens[0], num: true, value: r => r.tokens},
    {key: "tps", label: COLUMN.tps[0], num: true, value: r => r.tps},
    {key: "answered", label: "answered", num: true, value: r => r.done, tip: "Tasks with every rep graded / tasks it supports in the ticked suites."}];
  if (!cols.some(c => c.key === sort.key)) sort = {key: "score", dir: -1};
  const rows = sortRows(C_, cols, sort), btn = (id, cls, text) => `<button id="${id}" class="pill ${cls}" type="button" style="border:0;cursor:pointer;padding:6px 12px">${text}</button>`;
  const nArch = R.archived_configs;
  let h = `<div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:14px">${head}
    <label class="muted" for="viewsel">Compare:</label><select id="viewsel">${Object.entries(VIEWS).map(([k, [l, d]]) => `<option value="${k}" title="${esc(d)}" ${k === view ? "selected" : ""}>${l}</option>`).join("")}</select>
    <label class="muted" for="wsel">Weight:</label><select id="wsel"><option value="category" ${weight === "category" ? "selected" : ""}>each category equal</option><option value="task" ${weight === "task" ? "selected" : ""}>each task equal</option></select>
    ${btn("dropinc", "done", "Keep only models with every ticked suite complete")}${btn("best", "running", "Widest fair comparison")}${btn("selall", "done", "Tick all")}${nArch ? btn("arch2", "done", `${state.showArchived ? "Hide" : "Show"} ${nArch} archived config${nArch > 1 ? "s" : ""}`) : ""}</div>
    <div class="card kpi" style="margin-bottom:16px"><div class="v">${C_.length} models · ${R.common} shared tasks</div><div class="s">out of ${R.pool} tasks in the ticked suites${R.nobody ? ` (${R.nobody} not answered by any model yet)` : ""}. ${VIEWS[view][1]} A task counts once every ticked model that supports it has answered it; untick models or suites to widen the comparison.</div></div>`;
  if (!R.common) h += `<p class="err" role="alert">The ticked models share no graded tasks. Untick models with low coverage or use the button above.</p>`;
  const unit = state.xmetric;
  h += card("Quality vs speed, on the shared tasks" + xsel(), scatter(C_.filter(r => r.score != null).map(point), state.xmetric, v => ["time", "solved"].includes(unit) ? dur(v) : fmt(v)));
  h += card("Combined leaderboard", `<div class="hs"><table class="heat" data-table="combined"><tr>${header(cols, sort, "combined")}</tr>
    ${rows.map((r, i) => `<tr><td style="text-align:left">${modelCell(`<b>${i + 1}.</b>`, r.config, r.name, `${supTags(by[r.config].missing)}${impTag(by[r.config].imported)}${by[r.config].status === "archived" ? archTag() : ""}${oodTag(by[r.config].out_of_date)}`)}</td>
      <td style="background:${heat(r.score)}"><b>${pct(r.score)}</b></td>
      ${cats.map(k => r.categories[k] == null && r.na_categories[k] ? naCell(r.na_categories[k]) : `<td style="background:${heat(r.categories[k])}">${pct(r.categories[k])}</td>`).join("")}
      <td>${dur(r.wall)}</td><td>${fmt(r.tokens)}</td><td>${fmt(r.tps, 1)}</td><td class="muted" title="${r.reps}/${r.need_all} answers graded (tasks × reps)${r.of < R.pool ? `; ${R.pool - r.of} more tasks are n/a for this model` : ""}">${r.done}/${r.of}</td></tr>`).join("")}</table></div>`, "margin-top:16px");
  h += card("Models and suites to compare", picker(cfgs, graded), "margin-top:16px");
  shownNow = {cfgs, graded, cols};
  keepScroll($("#board-body"), ".hs", () => { $("#board-body").innerHTML = h; });
}

/** the controls of the combined board; `redraw` draws what the server last said again (sorting, the chart's axis) */
export function wireCombined(root, redraw) {
  const ticked = (list, key) => new Set(list.filter(x => x.selected).map(x => x[key]));
  root.addEventListener("change", e => {
    const t = e.target;
    if (t.id === "wsel") { weight = t.value; reload(); }
    else if (t.id === "viewsel") { view = t.value; reload(); }
    else if (t.dataset.s != null) { selS = ticked(R.suites, "name"); t.checked ? selS.add(t.dataset.s) : selS.delete(t.dataset.s); reload(); }
    else if (t.dataset.c != null) { selC = ticked(R.configs, "config"); t.checked ? selC.add(t.dataset.c) : selC.delete(t.dataset.c); reload(); }
  });
  root.addEventListener("click", e => {
    const id = e.target.closest("button")?.id, w = shownNow;
    if (id === "dropinc") { selC = new Set(w.cfgs.filter(c => c.complete).map(c => c.config)); reload(); }
    else if (id === "best") { selC = null; reload(); }
    else if (id === "arch2") { state.showArchived = !state.showArchived; reload(); }
    else if (id === "selall") { selC = new Set(w.cfgs.map(c => c.config)); selS = null; reload(); }
  });
  onSort(root, "combined", key => { sort = nextSort(sort, key, shownNow.cols); redraw(); });
}
