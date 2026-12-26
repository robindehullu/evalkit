/* The Live tab: the machine now and its history, studies and runs in progress, the latest queue run log (log.js). */
import {get} from "./api.js";
import {gauge, level, sparkline} from "./charts.js";
import {$, $$, card, showError} from "./dom.js";
import {ago, dur, esc, fmt, pct, shortDt, clock} from "./format.js";
import {icon} from "./icons.js";
import {RANGE, UNIT} from "./labels.js";
import {logView} from "./log.js";
import {parallelProgress} from "./parallel.js";
import {cfgHtml, suiteHtml} from "./names.js";
import {byTask, earlier, repRows, runPart, runStats, scoreColor, toRun} from "./runs.js";

let range = 10, procsOpen = false;   /* minutes shown in the machine history charts */
const GPU_TEMP_MAX = 95;
const loadLog = logView($("#live-log pre"));

/** one compact row per metric: its name (with note and maximum underneath), its history line and its value; the main
    metric of a card gets a small gauge instead. Metrics without history show a bar against the maximum. */
function metric(points, label, v, max, unit, key, {dec = 0, warn = .7, bad = .9, note = "", big = false} = {}) {
  const f = v == null ? 0 : Math.min(1, v / max), c = level(f, warn, bad);
  const pts = points.map((q, i) => [i, q[key]]).filter(x => x[1] != null);
  const h = big ? 30 : 24, n = Math.max(points.length - 1, 1);
  const shape = key && pts.length > 1 ? sparkline(pts, n, max, c, h) : `<div class="bar"><i style="width:${100 * f}%;background:${c}"></i></div>`;
  const sub = [note, `max ${fmt(max, dec)} ${unit}`].filter(Boolean).join(" · ");
  const tip = `${label}: ${v == null ? "–" : fmt(v, dec)} ${unit}, ${fmt(100 * f)}% of ${fmt(max, dec)} ${unit}${note ? ` (${note})` : ""}`;
  if (big) {
    return `<div class="met big" title="${esc(tip)}"><div class="mg">${gauge(v, max, warn, bad)}</div><div style="min-width:0">
      <div class="ml">${label} (${unit})<small>${sub}</small></div>${shape}</div></div>`;
  }
  return `<div class="met" title="${esc(tip)}"><div class="ml">${label}<small>${sub}</small></div>${shape}
    <div class="mv" style="color:${v == null ? "var(--muted)" : c}">${v == null ? "–" : fmt(v, dec)}<small> ${unit}</small></div></div>`;
}

const liveCard = (title, body) => card(icon("loader-circle", "spin run") + title + `<span class="livepill"><i></i>In progress</span>`, body, "margin-top:12px", "runcard");

function machineCards(m, P, lastTps) {
  const g = m.gpus[0] || {}, T = m.temps || {};
  const M = (...a) => metric(P, ...a);
  return `<div class="grid gc">
    ${card(icon("microchip") + `GPU <span class="tag" style="float:right">${esc(g.name || "")} · ${fmt(g.clock)} ${UNIT.mhz} · fan ${fmt(g.fan)}% · last answer ${lastTps ? fmt(lastTps) + " " + UNIT.tps : "–"}</span>`,
      M("GPU utilization", g.util, 100, "%", "util", {warn: 2, bad: 2, big: true}) +
      M("Power", g.power, g.power_limit || 350, UNIT.watt, "power", {warn: .8, bad: .95}) +
      M("Temperature", g.temp, GPU_TEMP_MAX, UNIT.celsius, "temp", {warn: .8, bad: .9}) +
      M("Memory (VRAM)", g.mem_used_gib, g.mem_total_gib || 1, UNIT.gib, "mem_gib", {dec: 1, warn: .85, bad: .95}))}
    ${card(icon("cpu") + `CPU <span class="tag" style="float:right">${m.cores ?? "?"} threads · load ${m.load ? m.load.map(x => fmt(x, 1)).join(" / ") : "–"}</span>`,
      M("CPU utilization", m.cpu, 100, "%", "cpu", {big: true}) + M("Temperature", T.cpu, 100, UNIT.celsius, "cpu_t", {warn: .8, bad: .9, note: "package"}))}
    ${card(icon("memory-stick") + "Memory",
      M("RAM in use", m.ram.used_gib, m.ram.total_gib, UNIT.gib, "ram_gib", {dec: 1, warn: .8, bad: .92, big: true, note: `${fmt(m.ram.total_gib - m.ram.used_gib, 1)} ${UNIT.gib} free`}) +
      M("RAM temperature", T.ram, 85, UNIT.celsius, "ram_t", {warn: .8, bad: .9, note: "hottest stick"}) +
      (m.swap.total_gib ? M("Swap in use", m.swap.used_gib, m.swap.total_gib, UNIT.gib, null, {dec: 1, warn: .5, bad: .8}) : ""))}
    ${card(icon("hard-drive") + "Storage",
      M("NVMe temperature", T.ssd, 85, UNIT.celsius, "ssd_t", {warn: .75, bad: .88, big: true, note: `slows down above ~75 ${UNIT.celsius}`}) +
      m.disks.map(x => M(x.path === "/" ? "System disk (/)" : x.path, x.used_gib, x.total_gib, UNIT.gib, null,
        {warn: .85, bad: .95, note: `${fmt(x.total_gib - x.used_gib)} ${UNIT.gib} free`})).join(""))}</div>`;
}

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
  const p = r.progress, f = p.total ? p.done / p.total : 0;
  const cells = x => toRun(x) ? "<td></td>".repeat(5) + `<td class="muted">${x.status === "running" ? "running now" : "waiting"}</td>` :
    `<td class="n">${fmt(x.gen_tokens)}</td><td class="n">${fmt(x.gen_tps, 1)}</td><td class="n">${dur(x.duration_s)}</td>
     <td class="n">${x.gpu_power_avg_w ? fmt(x.gpu_power_avg_w) + " " + UNIT.watt : "–"}</td>
     <td class="n" style="color:${scoreColor(x)}">${x.status !== "ok" ? "failed" : pct(x.score)}</td>
     <td class="muted">${ago(x.finished_at)}${x.run_id !== r.run_id ? ` · run #${x.run_id}` : ""}</td>`;
  return liveCard(`${suiteHtml(r.suite)} · ${cfgHtml(r.config)}`, `
    <div style="display:flex;gap:24px;align-items:center;flex-wrap:wrap"><div style="flex:1;min-width:260px">
      <div class="bar" style="height:14px"><i style="width:${100 * f}%;background:var(--good)"></i></div>
      <div class="tag" style="margin-top:6px">${p.done} of ${p.total} answers${runPart(r)}${earlier(p)} · run #${r.run_id} started ${ago(r.started_at)} · last answer ${ago(p.last)}</div></div></div>
    ${runStats(r)}
    <table style="margin-top:10px"><tr><th>task</th><th class="n">generated tokens</th><th class="n" title="Generation speed">${UNIT.tps}</th><th class="n">duration</th><th class="n">power</th><th class="n">score</th><th>finished</th></tr>
    ${repRows(byTask(r.recent), r, 7, cells)}</table>`);
}

export async function loadLive() {
  const root = $("#live-body");
  const [d, hs] = await Promise.all([get("/api/live"), get("/api/history?minutes=" + range)]);
  const m = d.machine, P = hs.points || [], ST = d.studies, PX = d.parallels;
  const keep = {};
  $$("#live pre[data-keep]").forEach(e => keep[e.dataset.keep] = {top: e.scrollTop, bottom: e.scrollHeight - e.scrollTop - e.clientHeight < 8});
  let h = `<div style="display:flex;gap:10px;align-items:center;margin:-8px 0 10px;font-size:13px"><label class="muted" for="rangesel">History in each chart:</label>
    <select id="rangesel">${Object.entries(RANGE).map(([k, l]) => `<option value="${k}" ${+k === range ? "selected" : ""}>${l}</option>`).join("")}</select>
    <span class="muted">${P.length ? `from ${range > 1440 ? shortDt(P[0].t) : clock(P[0].t)} to now (right edge)` : "no readings yet; the server records every 5 s"}</span></div>`;
  const lastTps = [...d.active[0]?.recent || []].sort((a, b) => b.started_at - a.started_at).find(r => r.gen_tps)?.gen_tps;
  h += machineCards(m, P, lastTps);
  if (!d.active.length && !ST.length && !PX.length) h += card(icon("activity") + "Active runs", `<span class="muted">Nothing is running.</span>`, "margin-top:12px");
  h += ST.map(studyCard).join("") + PX.map(parallelCard).join("") + d.active.map(runCard).join("");
  h += `<details id="procs" class="procs" ${procsOpen ? "open" : ""}><summary>${m.procs.length ? `${m.procs.length} evalkit and model-server process${m.procs.length === 1 ? "" : "es"}` : "no evalkit or model server running"}</summary>
    <pre data-keep="procs">${esc(m.procs.join("\n"))}</pre></details>`;
  root.innerHTML = h;
  $("#procs").ontoggle = e => procsOpen = e.target.open;
  $("#rangesel").onchange = e => { range = +e.target.value; loadLive().catch(err => showError("live", err)); };
  /* the list follows its last line unless you scrolled up */
  $$("#live pre[data-keep]").forEach(e => { const k = keep[e.dataset.keep]; e.scrollTop = !k || k.bottom ? e.scrollHeight : k.top; });
  $("#live-log").hidden = !m.log;
  if (m.log) {
    $("#live-log h3").innerHTML = icon("terminal") + `Latest queue run log: ${esc(m.log.file)} (updated ${dur(m.log.age_s)} ago)`;
    await loadLog(m.log.file);
  }
}
