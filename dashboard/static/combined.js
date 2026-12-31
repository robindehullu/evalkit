/* The "Shared tasks, all suites" board. The server (/api/combined, evalkit/combined.py) decides which tasks count and
   scores every model on them; this file sends what the person ticked and draws the answer. A task counts only if every
   ticked model has a graded answer to it, so no model is helped or hurt by what it has not run yet. The capabilities
   switched on (boardstate.js) decide which tasks are asked for, and a model that cannot take one of them is left out. Score = mean over categories (each category weighs the same).
   A selection that is null is the server's choice: every graded suite, the widest fair comparison of models. */
import {ApiError, get} from "./api.js";
import {heat, scatter} from "./charts.js";
import {dropSelection, isSelected, modelCurves, restoreModelCurves, selectedConfigs, selectVariant, settingsOf, tint, variantColour, wireModelCurves} from "./modelcurves.js";
import {lengthSwitch, lengthTable} from "./lengths.js";
import {$, card, clearError, keepScroll, showError} from "./dom.js";
import {dur, esc, fmt, groupBy, pct, plural} from "./format.js";
import {COLUMN, WORD} from "./labels.js";
import {capSwitches, state, withinColumn, xsel} from "./boardstate.js";
import {barState, cfgIcons, effTag, gapLine, groupCells, impTag, modelCell, oodTag} from "./model.js";
import {cfgModel, modelFamily, suiteFamily, suiteName} from "./names.js";
import {resultsHref} from "./results.js";
import {header, nextSort, onSort, sortRows} from "./table.js";

let R = null, selS = null, selC = null, head = "", gen = 0, sort = {key: "score", dir: -1}, shownCols = [];

/** the ticks that are still in the lists the server last sent (a config or suite can disappear between two refreshes) */
const keep = (sel, names) => sel && new Set([...sel].filter(x => names.includes(x)));

/** the combined board for what is ticked now, then drawn; the person's ticks are kept, the rest is the server's.
    current: false once the board has been left or asked for again (a late answer is dropped) */
export async function loadCombined(suiteSel, current = () => true) {
  head = suiteSel;
  const g = ++gen, ask = async () => {
    const q = new URLSearchParams();
    if (selS) q.set("suites", [...selS].join(","));
    if (state.asked) q.set("capabilities", state.asked.join(","));
    if (state.within) q.set("within", state.within);
    if (state.tasks) q.set("tasks", state.tasks);
    if (selC) q.set("configs", [...selC].join(","));
    const leads = selectedConfigs(R);
    if (leads.length) q.set("leads_of", leads.join(","));
    return get("/api/combined?" + q);
  };
  let r;
  try {
    r = await ask();
  } catch (e) {
    if (!(e instanceof ApiError) || e.status !== 400 || (!selS && !selC && !selectedConfigs(R).length)) throw e;
    dropSelection();
    selS = selC = null;   // the ticks name something that is gone: start again from the server's choice
    r = await ask();
  }
  if (g !== gen || !current()) return;   // another request was made, or another board is shown now
  R = r;
  selS = keep(selS, R.suites.map(s => s.name));
  selC = keep(selC, [...R.configs, ...R.left_out].map(c => c.config));   // one left out now is back with another capability
  drawCombined(suiteSel);
}

/** the board shown now, as the server sent it */
export const combinedBoard = () => R;

export const sortCombined = s => { sort = s; };

/** the person left this board: an answer still on its way is dropped */
export const leaveCombined = () => { gen++; };

const reload = () => loadCombined(head).then(() => clearError("board"), e => showError("board", e));

/** the model variant of a config on this board: its name and whether it takes images */
const variantKey = c => `${c.variant}|${c.vision}`;

/** what is compared, as chips to switch on and off: filled is compared, dashed is left out. A name that suites or models
    share is the label of their row, so a chip says only what differs. Complete is the normal case and says nothing:
    only gaps are written out, in orange when they affect the comparison shown (model and suite both ticked) */
function picker(cfgs, suites) {
  const on = new Set(suites.filter(s => s.selected).map(s => s.name));
  const variants = groupBy(cfgs, variantKey), nOn = variants.filter(([, cs]) => cs.some(c => c.selected)).length;
  const count = (n, all, word) => n === all ? `all ${plural(all, word)}` : `${n} of ${plural(all, word)}`;
  const chip = (attr, checked, text, tip, warn) => `<label class="chip${warn ? " warn" : ""}" title="${esc(tip)}"><input class="sr-only" type="checkbox" ${attr} ${checked ? "checked" : ""}>${text}</label>`;
  const row = (label, chips, notes = "") => `<div class="pickrow"><div class="fam">${esc(label)}</div><div><div class="chips">${chips}</div>${notes}</div></div>`;
  const matters = (c, g) => c.selected && on.has(g.suite);
  const suiteRows = groupBy(suites, s => suiteFamily(s.name)).map(([fam, ss]) => row(fam || "other", ss.map(s =>
    chip(`data-s="${esc(s.name)}" aria-label="suite ${esc(s.name)}"`, s.selected, esc(fam ? s.name.slice(fam.length + 1) : s.name), `${s.name}: ${suiteName(s.name)}`)).join("")));
  const modelRows = groupBy(variants, ([, cs]) => modelFamily(cs[0].config, cs[0].variant)).map(([fam, vs]) => {
    const rest = c => c.variant.slice(fam.length).trim() || c.variant;
    // a gap is a config's: it says whose when the row or the variant holds more than that one
    const who = (c, cs) => [vs.length > 1 ? esc(rest(c)) + cfgIcons(c.config) : "", cs.length > 1 ? effTag(c.config) : ""].join("");
    return row(fam, vs.map(([key, cs]) => chip(`data-mv="${esc(key)}" aria-label="${esc(cs[0].variant)}"`, cs.some(c => c.selected), esc(rest(cs[0])) + cfgIcons(cs[0].config),
      cs.map(c => `config ${c.config}${c.selected ? "" : " (left out)"}`).join(", "), cs.some(c => c.gaps.some(g => matters(c, g))))).join(""),
    vs.flatMap(([, cs]) => cs.filter(c => c.gaps.length).map(c => gapLine(who(c, cs), c.gaps, g => matters(c, g)))).join(""));
  });
  return `<p class="picksum">Comparing <b>${count(nOn, variants.length, "model variant")}</b> on <b>${count(on.size, suites.length, "suite")}</b>. <span class="muted">Click to add or leave out; <span class="chip key">dashed</span> is left out.</span></p>
    <div class="picker"><div><h4>Model variants</h4>${modelRows.join("")}</div><div><h4>Suites</h4>${suiteRows.join("")}</div></div>`;
}

export function drawCombined(suiteSel) {
  head = suiteSel || head;
  if (!R) return;
  const graded = R.suites.filter(s => s.counts), cfgs = [...R.configs].sort((a, b) => a.name.localeCompare(b.name)), by = Object.fromEntries(R.configs.map(c => [c.config, c]));
  const C_ = R.models, groups = R.groups, over = R.over_duration;
  const point = r => {
    const c = by[r.config];
    return {k: r.name, m: cfgModel(r.config), y: r.score, config: r.config, curve: over.curves[r.config], within: over.scores[r.config], x: {tokens: r.tokens, tps: r.tps}[state.xmetric],
      ...barState(r.config, {outdated: c.out_of_date, incomplete: !c.complete})};
  };
  const cols = [{key: "model", label: COLUMN.model[0], value: r => r.name, tip: COLUMN.model[1]}, {key: "score", label: COLUMN.score[0], num: true, value: r => r.score}, ...withinColumn(r => over.scores[r.config]),
    ...groups.map(g => ({key: "group:" + g.name, label: esc(g.name), num: true, value: r => r.groups[g.name], tip: g.text})),
    {key: "task_duration_s", label: COLUMN.task_duration_s[0], num: true, value: r => r.task_duration_s, tip: COLUMN.task_duration_s[1]},
    {key: "tokens", label: COLUMN.tokens[0], num: true, value: r => r.tokens, tip: COLUMN.tokens[1]},
    {key: "tps", label: COLUMN.tps[0], num: true, value: r => r.tps, tip: COLUMN.tps[1]},
    {key: "answered", label: "answered", num: true, value: r => r.done, tip: "Tasks with every rep graded / tasks that count in the ticked suites."}];
  if (!cols.some(c => c.key === sort.key)) sort = {key: "score", dir: -1};
  // a row per model variant, its main entry (evalkit/margin.py); its other efforts are rows under it once it is selected
  const B = R.by_variant, row = Object.fromEntries(C_.map(r => [r.config, r])), of = Object.fromEntries(B.variants.map(v => [v.main, v]));
  const heads = sortRows(B.variants.map(v => row[v.main]), [{...cols[0], value: r => of[r.config].name}, ...cols.slice(1)], sort);
  const cells = r => `<td style="background:${heat(r.score)}"><b>${pct(r.score)}</b></td>${state.within ? `<td style="background:${heat(over.scores[r.config])}">${pct(over.scores[r.config])}</td>` : ""}
      ${groupCells(groups, r.groups, {}, r.categories)}
      <td>${dur(r.task_duration_s)}</td><td>${fmt(r.tokens)}</td><td>${fmt(r.tps, 1)}</td><td class="muted" title="${r.reps}/${r.need_all} answers graded (tasks × reps)">${r.done}/${r.of}</td>`;
  const labels = c => `${impTag(by[c].imported)}${oodTag(by[c].out_of_date)}${B.rows[c]?.tied ? ` <span class="tie" title="${esc(WORD.tiedTip)}">${WORD.tied}</span>` : ""}`;
  const effort = (s, many) => s.effort ? `<span class="eff">${many ? `<i class="echip" style="${tint(s)}"></i>` : ""}${esc(s.effort)}</span>` : "";
  const variantRows = (r, i) => {
    const v = of[r.config], ss = settingsOf(R, v), many = ss.length > 1, on = many && isSelected(v.id), main = ss.find(s => s.config === r.config);
    const more = many ? ` <button type="button" class="linkish neff" data-pickv="${esc(v.id)}" aria-expanded="${on}">${on ? "hide the others" : `${ss.length} efforts`}</button>` : "";
    return `<tr style="${variantColour(R, v)}"><td style="text-align:left">${modelCell(`<b>${i + 1}.</b>`, r.config, v.name, effort(main, many) + more + labels(r.config), resultsHref({config: r.config}))}</td>${cells(r)}</tr>` +
      (on ? ss.filter(s => s !== main).map(s => `<tr class="sib" style="${variantColour(R, v)}"><td title="config ${esc(s.config)}"><span class="rail" style="${tint(s)}"></span><a class="plain" href="${esc(resultsHref({config: s.config}))}">${esc(s.effort)}</a>${labels(s.config)}</td>${cells(row[s.config])}</tr>`).join("") : "");
  };
  let h = `<div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:14px">${head}${capSwitches(R)}
    <span class="muted" title="A task counts once every ticked model variant has answered it.">${plural(B.variants.length, "model variant")} · ${R.common < R.pool ? `${R.common} of ${plural(R.pool, "task")} shared` : plural(R.common, "shared task")}${R.nobody ? ` (${R.nobody} not answered by any model variant yet)` : ""}</span></div>`;
  if (!R.common) h += `<p class="err" role="alert">The ticked model variants share no graded tasks. Leave out those with gaps, under “Model variants and suites to compare”.</p>`;
  const points = C_.filter(r => r.score != null).map(point);
  h += card("Quality vs speed, on the shared tasks" + xsel(true), lengthSwitch(R) + (["curve", "settings"].includes(state.xmetric) ? modelCurves(R, state.within, state.xmetric) : scatter(points, state.xmetric, fmt)));
  const byLength = lengthTable(R, state.within);
  if (byLength) h += card("Which model and effort for which tasks", byLength, "margin-top:16px");
  h += card("Combined leaderboard" + (R.tasks ? `, ${R.tasks} tasks` : ""), `<div class="hs"><table class="heat" data-table="combined"><tr>${header(cols, sort, "combined")}</tr>
    ${heads.map(variantRows).join("")}</table></div>`, "margin-top:16px");
  h += card("Model variants and suites to compare", picker(cfgs, graded), "margin-top:16px");
  shownCols = cols;
  keepScroll($("#board-body"), ".hs", () => { $("#board-body").innerHTML = h; restoreModelCurves($("#board-body")); });
}

/** the controls of the combined board; `redraw` draws what the server last said again (sorting, the chart's axis) */
export function wireCombined(root, redraw) {
  const ticked = (list, key) => new Set(list.filter(x => x.selected).map(x => x[key]));
  root.addEventListener("change", e => {
    const t = e.target;
    if (t.dataset.s != null) { selS = ticked(R.suites, "name"); t.checked ? selS.add(t.dataset.s) : selS.delete(t.dataset.s); reload(); }
    else if (t.dataset.mv != null) {
      // ticking a variant compares its configs that have every answer, or all of them when none has
      const all = R.configs.filter(c => variantKey(c) === t.dataset.mv), whole = all.filter(c => c.complete);
      selC = ticked(R.configs, "config");
      for (const c of all) selC.delete(c.config);
      if (t.checked) for (const c of whole.length ? whole : all) selC.add(c.config);
      reload();
    }
  });
  // the efforts open at once; who leads among them is the server's to say
  wireModelCurves(root, () => { redraw(); reload(); });
  root.addEventListener("click", e => {
    const v = e.target.closest("[data-pickv]")?.dataset.pickv, tasks = e.target.closest("[data-tasks]")?.dataset.tasks;
    if (tasks != null) { state.tasks = tasks || null; reload(); }
    if (v) selectVariant(v);
  });
  onSort(root, "combined", key => { sort = nextSort(sort, key, shownCols); redraw(); });
}
