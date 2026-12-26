/* The Parallel tab: one parallel run (evalkit/parallel.py) as parallel.summary gives it: per workload, tokens/s in all
   and per request against the number of requests at once, and every number of every level. It computes nothing of its
   own. #parallel/<id> shows that run, #parallel the newest. API: /api/parallels (the runs), /api/parallel?run=N.
   The Live and Runs tabs show a running test with parallelProgress(). */
import {get} from "./api.js";
import {line, SERIES} from "./charts.js";
import {$, card, keepScroll, statePill} from "./dom.js";
import {dt, dur, esc, fmt} from "./format.js";
import {STATE, UNIT} from "./labels.js";
import {cfgLabel} from "./names.js";
import {header, nextSort, onSort, sortRows} from "./table.js";

let listKey = "", pageKey = "", last = null;
const sort = {};   // a table's number on the page -> {key, dir}

export const parallelHref = id => id == null ? "#parallel" : `#parallel/${id}`;
const hashRun = () => +location.hash.split("/")[1] || null;

/** the name a setup is shown with: its model variant, with the config's name when two setups share it */
function names(setups) {
  const label = s => s.label ?? cfgLabel(s.config), all = setups.map(label);
  return new Map(setups.map(s => [s.config, all.filter(l => l === label(s)).length > 1 ? `${label(s)} · ${s.config}` : label(s)]));
}

const dot = i => `<span class="sdot" style="background:${SERIES[i % SERIES.length]}"></span>`;
const levelsOf = x => Object.keys(x.test.workloads).length * x.test.levels.length;

/** a config's line of status: how many of its levels are stored, and how it ended, as summary words it */
function outcome(s, total) {
  return `${s.levels.length} of ${total} levels · ${esc(s.outcome_text ?? "not finished")}` +
    (s.detail ? `<div class="tag bad wrap">${esc(s.detail)}</div>` : "");
}

function bar(x) {
  const p = x.progress, f = p.total ? Math.min(1, p.done / p.total) : 0;
  return `<div class="bar" style="height:14px"><i style="width:${100 * f}%;background:var(--good)"></i></div>`;
}

/** the progress of a run (an /api/parallel object): the bar, the configs, and the link to its tab */
export function parallelProgress(x) {
  const p = x.progress, name = names(x.setups), total = levelsOf(x);
  return `${bar(x)}
    <div class="tag" style="margin-top:6px">${p.done} of ${p.total} levels · parallel run #${x.run.id} · <a href="${parallelHref(x.run.id)}">speeds on Parallel →</a></div>
    ${x.setups.map((s, i) => `<div style="margin-top:6px;font-size:13px">${dot(i)}<span title="config ${esc(s.config)}">${esc(name.get(s.config))}</span>
      <span class="muted">· ${outcome(s, total)}</span></div>`).join("")}`;
}

function configs(x, name) {
  const total = levelsOf(x);
  return card("Configs", `${x.state === "running" ? bar(x) : ""}<div style="overflow-x:auto"><table><tr><th>model variant</th><th>engine</th><th class="n">model load</th><th>result</th></tr>
    ${x.setups.map((s, i) => `<tr><td>${dot(i)}<span title="config ${esc(s.config)}">${esc(name.get(s.config))}</span></td>
      <td title="${esc(s.engine_build ? JSON.stringify(s.engine_build) : "")}">${esc(s.engine ?? "–")}</td>
      <td class="n" title="${esc(s.server_log || "")}">${s.load_s == null ? "–" : dur(s.load_s)}</td>
      <td class="wraps">${outcome(s, total)}</td></tr>`).join("")}</table></div>`, "margin-top:16px");
}

/** the top of an axis above v whose four steps are round numbers */
function axisTop(v) {
  const step = v / 4, unit = 10 ** Math.floor(Math.log10(step));
  return 4 * unit * [1, 2, 2.5, 5, 10].find(m => m * unit >= step);
}

function chart(x, name, workload, key, title) {
  const series = x.setups.map((s, i) => ({name: name.get(s.config), color: SERIES[i % SERIES.length],
    pts: s.levels.filter(l => l.workload === workload).map(l => [x.test.levels.indexOf(l.level), l[key]])}));
  const top = Math.max(0, ...series.flatMap(s => s.pts.map(q => q[1] ?? 0)));
  const body = !top ? `<div class="empty">No level with a speed yet.</div>`
    : line(series, {w: matchMedia("(max-width:560px)").matches ? 320 : 440, h: 240, labels: x.test.levels, ymax: axisTop(top), yfmt: v => fmt(v, axisTop(top) < 10 ? 1 : 0), dots: true,
      legend: false, label: `${title} against requests at once`,
      tip: (s, q) => `${s.name}, ${x.test.levels[q[0]]} at once: ${fmt(q[1], 1)} ${UNIT.tps}`});
  return `<figure class="pchart"><figcaption>${title} <span class="muted">(${UNIT.tps})</span></figcaption>${body}
    <div class="tag" style="text-align:center">requests at once</div></figure>`;
}

const NONE = "–";
const cell = (value, text, why) => `<td class="n"${value == null && why ? ` title="${esc(why)}" style="cursor:help"` : ""}>${value == null ? NONE : text}</td>`;
const num = (v, d = 0, why) => cell(v, fmt(v, d), why);
const sec = (v, why) => cell(v, `${fmt(v, 2)} ${UNIT.seconds}`, why);

/* [key, heading, tooltip, value to sort by, cell(row, summary)] */
const COLUMNS = [
  ["level", "at once", "Requests at once.", r => r.level, r => `<td class="n">${r.level}</td>`],
  ["total_tps", `total ${UNIT.tps}`, "Tokens generated per second by all requests together, while every client had a request in flight.", r => r.total_tps,
    r => num(r.total_tps, 1, "The clients were never all busy.")],
  ["gain", "gain", "Total speed over that of 1 request at once, same workload.", r => r.gain,
    r => cell(r.gain, `${fmt(r.gain, 2)}x`, "There is no total speed for this level or for 1 at once.")],
  ["request_tps", `${UNIT.tps} per request`, `Median ${UNIT.tps} of one reply after its first token.`, r => r.request_tps, r => num(r.request_tps, 1)],
  ["ttft_p50_s", "time to first token", "Median time from sending a request to its first token.", r => r.ttft_p50_s, r => sec(r.ttft_p50_s)],
  ["ttft_p95_s", "p95", "95th percentile of the time to first token: 95 of 100 requests waited no longer.", r => r.ttft_p95_s,
    (r, x) => sec(r.ttft_p95_s, `Needs ${x.p95_min} replies with a first token; this level had ${r.ok}.`)],
  ["ok", "replies", "Replies / requests sent.", r => r.ok, r => `<td class="n">${r.ok}/${r.requests}</td>`],
  ["failed", "failed", "Requests that failed, by kind.", r => r.requests - r.ok,
    r => { const f = Object.entries(r.failed); return f.length ? `<td class="bad">${f.map(([k, n]) => `${esc(k)} ${n}`).join(", ")}</td>` : `<td class="muted">none</td>`; }],
  ["busy_s", "busy time", "Time in which every client had a request in flight.", r => r.busy_s, r => cell(r.busy_s, `${fmt(r.busy_s, 1)} ${UNIT.seconds}`)],
  ["prompt_tokens", "prompt tokens", "Mean prompt tokens per reply.", r => r.prompt_tokens, r => num(r.prompt_tokens)],
  ["cached_tokens", "cached tokens", "Mean prompt tokens served from the cache.", r => r.cached_tokens, r => num(r.cached_tokens)],
  ["gen_tokens", "generated tokens", "Mean tokens generated per reply.", r => r.gen_tokens, r => num(r.gen_tokens)],
  ["vram_peak_mib", `VRAM (${UNIT.gib})`, "Peak use of the whole GPU.", r => r.vram_peak_mib,
    r => cell(r.vram_peak_mib, fmt(r.vram_peak_mib / 1024, 1))],
  ["gpu_power_avg_w", `power (${UNIT.watt})`, "Mean GPU power.", r => r.gpu_power_avg_w, r => num(r.gpu_power_avg_w)],
];

function table(x, name, workload, n) {
  const cols = [{key: "config", label: "model variant", value: r => r.order},
    ...COLUMNS.map(([key, label, tip, value]) => ({key, label, tip, num: true, value}))];
  const rows = x.setups.flatMap((s, i) => s.levels.filter(l => l.workload === workload)
    .map(l => ({...l, i, config: s.config, order: i * 1e6 + l.level})));
  if (!rows.length) return `<div class="empty">No level of this workload has run yet.</div>`;
  const by = sort[n] ??= {key: "config", dir: 1};
  return `<div class="hs"><table><tr>${header(cols, by, "parallel-" + n)}</tr>
    ${sortRows(rows, cols, by).map(r => `<tr><td>${dot(r.i)}<span title="config ${esc(r.config)}">${esc(name.get(r.config))}</span></td>${COLUMNS.map(c => c[4](r, x)).join("")}</tr>`).join("")}</table></div>`;
}

function workload(x, name, w, n) {
  const legend = `<div class="plegend">${x.setups.map((s, i) => `<span>${dot(i)}${esc(name.get(s.config))}</span>`).join("")}</div>`;
  return card(`${esc(w)} <span class="muted" style="font-weight:400">a reply of at most ${fmt(x.test.workloads[w].max_tokens)} tokens</span>`,
    `${legend}<div class="pcharts">${chart(x, name, w, "total_tps", "All requests together")}${chart(x, name, w, "request_tps", "Per request")}</div>
    ${table(x, name, w, n)}`, "margin-top:16px");
}

function page(x) {
  const r = x.run, t = x.test, p = x.progress, name = names(x.setups);
  const head = `<div class="tag" style="margin:12px 0">${statePill(x.state)} parallel test <b>${esc(r.test)}</b>, run ${r.id} · started ${dt(r.started_at)}${r.finished_at ? `, finished ${dt(r.finished_at)}` : ""}
    · ${p.done} of ${p.total} levels<br>${esc(t.description)}<br>${fmt(t.context)} tokens of context per request; requests per level: ${t.levels.map(n => `${n} at once ${fmt(t.requests[n])}`).join(", ")}
    ${r.notes ? `<br>note: ${esc(r.notes)}` : ""}${r.evalkit_dirty ? `<br><span class="tag warn">made with uncommitted code changes</span>` : ""}
    ${x.state === "stalled" ? `<br><span class="tag warn">${STATE.stalled[3]}</span>` : ""}</div>`;
  return head + configs(x, name) +
    Object.keys(t.workloads).map((w, n) => workload(x, name, w, n)).join("") +
    `<p class="tag" style="margin-top:12px">Total speed counts only the time in which every client had a request in flight. The 95th percentile needs ${x.p95_min} replies. A dash is a number the requests do not give. Speed only: the replies are not graded.<br>${esc(x.level_1_text)}</p>`;
}

/** draw `last`, only when it or a sort changed, so a refresh does not take away a tooltip or a scroll position */
function draw() {
  const key = JSON.stringify([last, sort]);
  if (key === pageKey) return;
  pageKey = key;
  keepScroll($("#parallel-body"), ".hs", () => $("#parallel-body").innerHTML = page(last));
}

export async function loadParallel() {
  const list = await get("/api/parallels"), pick = $("#parallel-run");
  const key = JSON.stringify(list.map(r => [r.id, r.state]));
  if (key !== listKey) {
    listKey = key;
    pick.innerHTML = list.map(r => `<option value="${r.id}">${esc(r.test)} · run ${r.id} · ${esc(r.state)} · ${dt(r.started_at)}</option>`).join("");
  }
  const id = hashRun() ?? list[0]?.id;
  pick.value = id ?? "";
  if (id == null) {
    pageKey = "";
    $("#parallel-body").innerHTML = `<div class="empty">No parallel test has run yet. Queue one with <code>evalkit queue add -p &lt;name&gt;</code>.</div>`;
    return;
  }
  try {
    last = await get(`/api/parallel?run=${id}`);
  } catch (e) {
    pageKey = "";
    $("#parallel-body").innerHTML = "";
    throw e;
  }
  draw();
}

export function initParallel() {
  $("#parallel-run").onchange = e => { location.hash = parallelHref(+e.target.value); };
  const cols = [{key: "config"}, ...COLUMNS.map(c => ({key: c[0], num: true}))];
  for (const i of [0, 1, 2, 3]) {   // one table per workload, in the order the page draws them
    onSort($("#parallel"), "parallel-" + i, key => { sort[i] = nextSort(sort[i], key, cols); draw(); });
  }
}
