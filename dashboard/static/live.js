/* The Live tab: studies, parallel tests and runs in progress, the latest queue run log (log.js). */
import {get} from "./api.js";
import {$, $$, card} from "./dom.js";
import {ago, dur, esc, fmt, pct} from "./format.js";
import {icon} from "./icons.js";
import {UNIT} from "./labels.js";
import {logView} from "./log.js";
import {parallelProgress} from "./parallel.js";
import {cfgHtml, suiteHtml} from "./names.js";
import {noAnswer, repDuration, repRows, runBar, runFacts, runStats, scoreColor} from "./runs.js";

let procsOpen = false;
const loadLog = logView($("#live-log pre"));

const liveCard = (title, body, facts = "") => card(icon("loader-circle", "spin run") + `<span>${title}</span><span class="livepill"><i></i>In progress</span>` + facts, body, "", "runcard");

function studyCard(e) {
  const f = e.starts_total ? Math.min(1, e.starts_done / e.starts_total) : 0, l = e.last;
  return liveCard(`Study ${esc(e.study)}`, `<div class="bar" style="height:14px"><i style="width:${100 * f}%;background:var(--good)"></i></div>
    <div class="tag" style="margin-top:6px">${e.starts_done} of ${e.starts_total} server starts (${e.candidates} candidates${e.dropped ? `, ${e.dropped} stopped by the race` : ""}; later stages may add more) · study run #${e.id} started ${ago(e.started_at)}${l ? ` · last probe ${ago(l.started_at)}` : ""}</div>
    ${l ? `<div class="tag" style="margin-top:6px">now: ${esc(l.grp)}/${esc(l.name)}, round ${l.round}, ${esc(l.probe)}${l.gen_tps ? ` · ${fmt(l.gen_tps, 1)} ${UNIT.tps}` : ""}</div>` : ""}
    ${e.notes ? `<div class="muted" style="margin-top:6px">${esc(e.notes)}</div>` : ""}`);
}

const parallelCard = x => liveCard(`Parallel test ${esc(x.run.test)}`, parallelProgress(x) +
  `<div class="tag" style="margin-top:6px">started ${ago(x.run.started_at)}${x.run.notes ? ` · ${esc(x.run.notes)}` : ""}</div>`);

function runCard(r) {
  const cells = x => noAnswer(x) ? `<td></td><td></td><td class="n">${repDuration(x)}</td><td></td><td></td><td class="muted">${noAnswer(x)}</td>` :
    `<td class="n">${fmt(x.gen_tokens)}</td><td class="n">${fmt(x.gen_tps, 1)}</td><td class="n">${repDuration(x)}</td>
     <td class="n">${x.gpu_power_avg_w ? fmt(x.gpu_power_avg_w) + " " + UNIT.watt : "–"}</td>
     <td class="n" style="color:${scoreColor(x)}">${x.status !== "ok" ? "failed" : pct(x.score)}</td>
     <td class="muted">${ago(x.finished_at)}${x.run_id !== r.run_id ? ` · run #${x.run_id}` : ""}</td>`;
  return liveCard(`${suiteHtml(r.suite)} · ${cfgHtml(r.config)}`, `
    ${runBar(r)}
    ${runStats(r)}
    <table style="margin-top:10px"><tr><th>task</th><th class="n">generated tokens</th><th class="n" title="Generation speed">${UNIT.tps}</th><th class="n">duration</th><th class="n">power</th><th class="n">score</th><th>finished</th></tr>
    ${repRows(r, 7, cells)}</table>`, runFacts(r));
}

export async function loadLive() {
  const root = $("#live-body");
  const d = await get("/api/live"), m = d.machine, ST = d.studies, PX = d.parallels;
  const keep = {};
  $$("#live pre[data-keep]").forEach(e => keep[e.dataset.keep] = {top: e.scrollTop, bottom: e.scrollHeight - e.scrollTop - e.clientHeight < 8});
  const cards = [...ST.map(studyCard), ...PX.map(parallelCard), ...d.active.map(runCard)];
  if (!cards.length) cards.push(card(icon("activity") + "Active runs", `<span class="muted">Nothing is running.</span>`));
  root.innerHTML = `<div class="stack">${cards.join("")}</div>
    <details id="procs" class="procs" ${procsOpen ? "open" : ""}><summary>${m.procs.length ? `${m.procs.length} evalkit and model-server process${m.procs.length === 1 ? "" : "es"}` : "no evalkit or model server running"}</summary>
    <pre data-keep="procs">${esc(m.procs.join("\n"))}</pre></details>`;
  $("#procs").ontoggle = e => procsOpen = e.target.open;
  /* the list follows its last line unless you scrolled up */
  $$("#live pre[data-keep]").forEach(e => { const k = keep[e.dataset.keep]; e.scrollTop = !k || k.bottom ? e.scrollHeight : k.top; });
  $("#live-log").hidden = !m.log;
  if (m.log) {
    $("#live-log h3").innerHTML = icon("terminal") + `Latest queue run log: ${esc(m.log.file)} (updated ${dur(m.log.age_s)} ago)`;
    await loadLog(m.log.file);
  }
}
