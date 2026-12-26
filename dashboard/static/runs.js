/* Pieces of a run shared by the Live tab's run card and the Runs tab's "Now running" card and run history.
   `a` is one entry of /api/live "active"; the speed and power are means over the run's own recent answers (up to 15). */
import {ago, dur, esc, fmt, pct, plural} from "./format.js";
import {BASIS, COLUMN, UNIT, WORD} from "./labels.js";
import {cfgHtml, suiteName} from "./names.js";
import {resultsHref} from "./results.js";

export function etaBasis(basis, load) {
  const e = Object.entries(basis || {}).sort((x, y) => y[1] - x[1]);
  return (e.length ? "Estimated per task. " + e.map(([k, n]) => `${plural(n, "answer")}: ${BASIS[k] || k}`).join("; ") + "." : "") +
    (load ? ` Plus ~${dur(load)} to load the model.` : "");
}

const runAvg = a => {
  const own = a.recent.filter(x => x.run_id === a.run_id && x.status === "ok");
  return k => {
    const v = own.map(x => x[k]).filter(x => x != null);
    return v.length ? v.reduce((s, x) => s + x, 0) / v.length : null;
  };
};

export function runStats(a) {
  const p = a.progress, avg = runAvg(a), tps = avg("gen_tps"), pw = avg("gpu_power_avg_w"), E = a.eta || null;
  const left = E ? E.suite_left : Math.max(0, p.total - p.done), ls = E ? E.suite_s : null;
  const tip = E ? etaBasis(E.basis) : "";
  const st = [["score so far", pct(p.score)], ["generation speed", tps ? `${fmt(tps, 1)} ${UNIT.tps}` : "–"], ["task duration", dur(p.task_duration_s), COLUMN.task_duration_s[1]],
    ["GPU power", pw ? fmt(pw) + " " + UNIT.watt : "–"], ["suite left", !left ? "done" : ls != null ? "~" + dur(ls) : "–", tip]];
  if (E && a.collection && a.collection !== a.suite) {
    st.push(["collection left", !E.total_left ? "done" : "~" + dur(E.total_s), `${plural(E.total_left, "answer")} left in ${suiteName(a.collection)}. ${tip}`]);
  }
  return `<div class="dst">${st.map(([l, v, t]) => `<div${t ? ` title="${esc(t)}" style="cursor:help"` : ""}><i>${l}</i><b>${v}</b></div>`).join("")}</div>`;
}

export const runPart = a => a.collection && a.collection !== a.suite ? ` (in the collection ${esc(suiteName(a.collection))})` : "";

/** a run in a run list: its config, with the version when the config has had more than one */
export const runCfg = x => cfgHtml(x.config) +
  (x.config_versions > 1 ? ` <span class="tag" title="config version ${x.config_version} of ${x.config_versions}">v${x.config_version}</span>` : "");

/** the answers of a run: made / asked. An answer a later rerun replaced, or that was set aside, was made fine: counted as
    made and shown as replaced. Only answers that failed when they ran are red (and say "failed"). */
export function runAnswers(x) {
  const rep = x.samples_replaced || 0, bad = x.samples_failed || 0;
  return `<td class="n" title="${x.samples_ok} still counted${rep ? `, ${rep} replaced by a later rerun or set aside` : ""}${bad ? `, ${bad} failed` : ""}">` +
    `${x.samples - bad}/${x.samples}${rep ? ` <span class="muted">· ${rep} replaced</span>` : ""}${bad ? ` <span style="color:var(--bad)">· ${bad} failed</span>` : ""}</td>`;
}

/** a task rep this run has no answer for yet: an empty row */
export const toRun = x => x.status === "pending" || x.status === "running";
export const outdatedPill = () => `<span class="pill outdated" title="${esc(WORD.outdatedTip)}">${WORD.outdated}</span> `;

/** recent answers with the reps of a task together (#1 first), the most recently answered task on top; only whole tasks, until there are at least min rows */
export function byTask(list, min = Infinity) {
  const g = new Map();
  for (const x of list) {
    if (!g.has(x.task_id)) g.set(x.task_id, []);
    g.get(x.task_id).push(x);
  }
  const out = [];
  for (const reps of g.values()) {
    if (out.length >= min) break;
    out.push(...reps.sort((a, b) => a.rep - b.rep));
  }
  return out;
}

export const earlier = p => {
  const a = [p.reused ? `${p.reused} reused from earlier runs` : "",
    p.out_of_date ? `<span class="tag warn">${p.out_of_date} ${WORD.outdated}, made again in this run</span>` : ""].filter(Boolean);
  return a.length ? ` (${a.join(", ")})` : "";
};

const rowAttr = (x, r) => x.out_of_date ? ` style="opacity:.75" title="Answered by run #${x.run_id}, ${WORD.outdated}: this run makes it again"`
  : x.run_id !== r.run_id ? ` style="opacity:.6" title="Answered by run #${x.run_id}; this run reuses it"` : "";

/** rows for byTask(list). A task with one rep is one row; with several, the task name gets its own row and each rep a row
    under it, led by its number. cells(x) gives the other columns, tip(x) an optional tooltip of the first. */
export function repRows(list, a, cols, cells, tip) {
  const n = {}, name = x => `<a class="plain" href="${esc(resultsHref({scope: a.suite, task: x.task_id, config: a.config}))}" title="Read its answers">${esc(x.task_id)}</a>`;
  for (const x of list) n[x.task_id] = (n[x.task_id] || 0) + 1;
  return list.map((x, i) => {
    const t = tip ? ` title="${esc(tip(x))}"` : "", old = x.out_of_date ? outdatedPill() : "";
    if (n[x.task_id] === 1) {
      return `<tr${rowAttr(x, a)}><td${t}><div class="one"><span>${name(x)}${x.rep > 1 ? ` <span class="muted">#${x.rep}</span>` : ""}</span>${old}</div></td>${cells(x)}</tr>`;
    }
    return (list[i - 1]?.task_id !== x.task_id ? `<tr class="grp"><td colspan="${cols}">${name(x)}</td></tr>` : "") +
      `<tr class="rep"${rowAttr(x, a)}><td class="branch"${t}>#${x.rep} ${old}</td>${cells(x)}</tr>`;
  }).join("");
}

/** the colour of a score: full marks green, partial amber, none red (the score is always printed next to it) */
export const scoreColor = x => x.score == null ? "" : x.score >= 1 ? "var(--good)" : x.score > 0 ? "var(--warn)" : "var(--bad)";
