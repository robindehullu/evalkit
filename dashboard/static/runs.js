/* Pieces of a run for the Runs tab's "Now running" card and run history.
   `a` is one entry of /api/live "active"; the speed and power are means over the run's own answers. */
import {dt, dur, esc, fmt, pct, plural, since} from "./format.js";
import {icon} from "./icons.js";
import {BASIS, COLUMN, UNIT, WORD} from "./labels.js";
import {cfgHtml} from "./model.js";
import {suiteName} from "./names.js";
import {resultsHref} from "./results.js";

export function etaBasis(basis, load) {
  const e = Object.entries(basis || {}).sort((x, y) => y[1] - x[1]);
  return (e.length ? "Estimated per task. " + e.map(([k, n]) => `${plural(n, "answer")}: ${BASIS[k] || k}`).join("; ") + "." : "") +
    (load ? ` Plus ~${dur(load)} to load the model.` : "");
}

const runAvg = a => {
  const own = a.reps.filter(x => x.run_id === a.run_id && x.status === "ok");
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

/** a fact about a run or queue item: an icon and a few words, spelled out in its tooltip */
export const fact = (ic, text, tip, cls = "") => `<span class="fact ${cls}" title="${esc(tip)}">${icon(ic)}${text}</span>`;
export const elapsed = (t, what) => fact("clock", dur(since(t)), `${what} started ${dt(t)}`);
const collectionFact = a => a.collection && a.collection !== a.suite ? fact("layers", esc(suiteName(a.collection)), `Part of the collection ${suiteName(a.collection)}`) : "";
export const runFacts = a => `<span class="runfacts">${collectionFact(a)}${elapsed(a.started_at, `Run #${a.run_id}`)}<span class="fact" title="Run ${a.run_id}">#${a.run_id}</span></span>`;

/** how far a run is: its bar, the answers it has of those it needs and, when there are any, those it did not have to make or makes again */
export function runBar(a) {
  const p = a.progress, f = p.total ? Math.min(1, p.done / p.total) : 0;
  return `<div class="prog"><div class="bar"><i style="width:${100 * f}%;background:var(--good)"></i></div>
    <b title="${p.done} of ${plural(p.total, "answer")}">${p.done}/${p.total}</b>
    ${p.reused ? fact("rotate-ccw-clock", p.reused, `${plural(p.reused, "answer")} reused from earlier runs`) : ""}
    ${p.out_of_date ? fact("rotate-ccw", p.out_of_date, `${plural(p.out_of_date, "answer")} ${WORD.outdated}, made again in this run`, "warn") : ""}</div>`;
}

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

/** how long a rep took, or has taken until now */
export const repDuration = x => x.status === "running" ? (x.started_at ? dur(since(x.started_at)) : "") : noAnswer(x) ? "" : dur(x.duration_s);
/** what a row without an answer says in its last column: null when there is an answer */
export const noAnswer = x => x.status === "running" ? icon("loader-circle", "spin run") + (x.started_at ? "running" : "starting") : x.status === "pending" ? "waiting"
  : x.status === "na" ? `<span title="${esc(WORD.naTip(x.na))}" style="cursor:help">${WORD.na}</span>` : null;
export const outdatedPill = () => `<span class="pill outdated" title="${esc(WORD.outdatedTip)}">${WORD.outdated}</span> `;

const rowAttr = (x, r) => x.out_of_date ? ` style="opacity:.75" title="Answered by run #${x.run_id}, ${WORD.outdated}: this run makes it again"`
  : x.run_id !== r.run_id ? ` style="opacity:.6" title="Answered by run #${x.run_id}; this run reuses it"` : "";

/** rows for every task of a run (a.reps, whose reps of a task follow each other). A task with one rep, or whose reps all
    wait, is one row; else the task name gets its own row and each rep a row under it, led by its number. The name row
    shows how the model variants do on the task (a.task_means), so a task that has that gets one for a single rep too,
    unless the rep waits or is n/a: its row has room for them. cells(x, mean) gives the other columns of a rep,
    meanCells(mean) those of a name row. */
export function repRows(a, cols, cells, meanCells) {
  const started = new Set(a.reps.filter(x => x.status !== "pending").map(x => x.task_id));
  const list = a.reps.filter((x, i) => started.has(x.task_id) || a.reps[i - 1]?.task_id !== x.task_id);
  const n = {}, name = x => `<a class="plain" href="${esc(resultsHref({scope: a.suite, task: x.task_id, config: a.config}))}" title="Read its answers">${esc(x.task_id)}</a>`;
  const mean = x => a.task_means[x.task_id], noNumbers = x => x.status === "pending" || x.status === "na";
  for (const x of list) n[x.task_id] = (n[x.task_id] || 0) + 1;
  return list.map((x, i) => {
    const old = x.out_of_date ? outdatedPill() : "";
    if (n[x.task_id] === 1 && (!mean(x) || noNumbers(x))) {
      return `<tr${rowAttr(x, a)}><td><div class="one"><span>${name(x)}${x.rep > 1 && started.has(x.task_id) ? ` <span class="muted">#${x.rep}</span>` : ""}</span>${old}</div></td>${cells(x, mean(x))}</tr>`;
    }
    return (list[i - 1]?.task_id !== x.task_id ? `<tr class="grp">${mean(x) ? `<td>${name(x)}</td>${meanCells(mean(x))}<td></td>` : `<td colspan="${cols}">${name(x)}</td>`}</tr>` : "") +
      `<tr class="rep"${rowAttr(x, a)}><td class="branch">#${x.rep} ${old}</td>${cells(x)}</tr>`;
  }).join("");
}

/** the colour of a score: full marks green, partial amber, none red (the score is always printed next to it) */
export const scoreColor = x => x.score == null ? "" : x.score >= 1 ? "var(--good)" : x.score > 0 ? "var(--warn)" : "var(--bad)";
