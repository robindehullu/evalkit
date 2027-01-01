/* The hardware bar at the bottom of every page: one quiet line of readings that opens into the machine's cards, with
   their history, while the mouse is on it. A click (or Enter, or a tap) keeps it open; another one or Escape closes it. */
import {ApiError, get} from "./api.js";
import {gauge, level, sparkline} from "./charts.js";
import {$, $$, card, errorHtml} from "./dom.js";
import {clock, esc, fmt, shortDt} from "./format.js";
import {icon} from "./icons.js";
import {RANGE, UNIT} from "./labels.js";

const EVERY = 5000;             /* ms between readings, while the page is visible */
const REST = 150, LINGER = 300; /* ms the mouse rests on the bar before it opens, and is off it before it closes */
/* where a temperature (°C) counts as high: its scale, and the shares of it that turn amber and red */
const TEMP = {
  gpu: {max: 95, warn: .8, bad: .9},
  cpu: {max: 100, warn: .8, bad: .9},
  ram: {max: 85, warn: .8, bad: .9},
  ssd: {max: 85, warn: .75, bad: .88},
};
const ROOM = 20;                /* °C taken for the time without readings, when the machine was most likely off; other metrics take 0 */
let range = 10;                 /* minutes shown in the history charts */
let open = false, pinned = false, points = [], timer = 0;

/** one compact row per metric: its name (with note and maximum underneath), its history line and its value; the main
    metric of a card gets a small gauge instead. Metrics without history show a bar against the maximum. */
function metric(label, v, max, unit, key, {dec = 0, warn = .7, bad = .9, note = "", big = false, rest = 0} = {}) {
  const f = v == null ? 0 : Math.min(1, v / max), c = level(f, warn, bad);
  const pts = points.map((q, i) => [i, q[key]]).filter(x => x[1] != null);
  const h = big ? 30 : 24, n = Math.max(points.length - 1, 1);
  const shape = key && pts.length > 1 ? sparkline(pts, n, max, c, h, rest) : `<div class="bar"><i style="width:${100 * f}%;background:${c}"></i></div>`;
  const sub = [note, `max ${fmt(max, dec)} ${unit}`].filter(Boolean).join(" · ");
  const tip = `${label}: ${v == null ? "–" : fmt(v, dec)} ${unit}, ${fmt(100 * f)}% of ${fmt(max, dec)} ${unit}${note ? ` (${note})` : ""}`;
  if (big) {
    return `<div class="met big" title="${esc(tip)}"><div class="mg">${gauge(v, max, warn, bad)}</div><div style="min-width:0">
      <div class="ml">${label} (${unit})<small>${sub}</small></div>${shape}</div></div>`;
  }
  return `<div class="met" title="${esc(tip)}"><div class="ml">${label}<small>${sub}</small></div>${shape}
    <div class="mv" style="color:${v == null ? "var(--muted)" : c}">${v == null ? "–" : fmt(v, dec)}<small> ${unit}</small></div></div>`;
}

const temperature = (label, v, part, key, options = {}) => metric(label, v, TEMP[part].max, UNIT.celsius, key, {...TEMP[part], rest: ROOM, ...options});

function cards(m) {
  const g = m.gpus[0] || {}, T = m.temps, free = x => x.total_gib - x.used_gib;
  return (m.gpu_error ? card(icon("microchip") + "GPU", `<p class="err" role="alert">${esc(m.gpu_error)}</p>`) :
    card(icon("microchip") + `GPU <span class="tag">${esc(g.name || "")} · ${fmt(g.clock)} ${UNIT.mhz} · fan ${fmt(g.fan)}%</span>`,
      metric("GPU utilization", g.util, 100, "%", "util", {warn: 2, bad: 2, big: true}) +
      metric("Power", g.power, g.power_limit || 350, UNIT.watt, "power", {warn: .8, bad: .95}) +
      temperature("Temperature", g.temp, "gpu", "temp") +
      metric("Memory (VRAM)", g.mem_used_gib, g.mem_total_gib || 1, UNIT.gib, "mem_gib", {dec: 1, warn: .85, bad: .95}))) +
    card(icon("cpu") + `CPU <span class="tag">${m.cores ?? "?"} threads · load ${m.load.map(x => fmt(x, 1)).join(" / ")}</span>`,
      metric("CPU utilization", m.cpu, 100, "%", "cpu", {big: true}) + temperature("Temperature", T.cpu, "cpu", "cpu_t", {note: "package"})) +
    card(icon("memory-stick") + "Memory",
      metric("RAM in use", m.ram.used_gib, m.ram.total_gib, UNIT.gib, "ram_gib", {dec: 1, warn: .8, bad: .92, big: true, note: `${fmt(free(m.ram), 1)} ${UNIT.gib} free`}) +
      temperature("RAM temperature", T.ram, "ram", "ram_t", {note: "hottest stick"}) +
      (m.swap.total_gib ? metric("Swap in use", m.swap.used_gib, m.swap.total_gib, UNIT.gib, null, {dec: 1, warn: .5, bad: .8}) : "")) +
    card(icon("hard-drive") + "Storage",
      temperature("NVMe temperature", T.ssd, "ssd", "ssd_t", {big: true, note: `slows down above ~75 ${UNIT.celsius}`}) +
      m.disks.map(x => metric(x.path === "/" ? "System disk (/)" : esc(x.path), x.used_gib, x.total_gib, UNIT.gib, null,
        {warn: .85, bad: .95, note: `${fmt(free(x))} ${UNIT.gib} free`})).join(""));
}

/** the closed bar: grey text; only a temperature in the red takes a colour, so an ordinary busy machine stays quiet */
function line(m) {
  const g = m.gpus[0] || {}, T = m.temps;
  const share = v => `<span class="u">${fmt(v)}%</span>`;
  const temp = (v, part) => {
    if (v == null) return "";
    return `<span${v / TEMP[part].max >= TEMP[part].bad ? ' style="color:var(--bad)"' : ""}>${fmt(v)} ${UNIT.celsius}</span>`;
  };
  const size = x => `<span>${fmt(x.used_gib, 1)} / ${fmt(x.total_gib)} ${UNIT.gib}</span>`;
  const part = (ic, name, ...values) => `<span class="hw-part">${icon(ic)}${name}${values.join("")}</span>`;
  return (m.gpu_error ? part("microchip", "GPU", '<span style="color:var(--bad)">no readings</span>') :
    part("microchip", "GPU", share(g.util), temp(g.temp, "gpu")) +
    part("layers", "VRAM", size({used_gib: g.mem_used_gib, total_gib: g.mem_total_gib}))) +
    part("cpu", "CPU", share(m.cpu), temp(T.cpu, "cpu")) +
    part("memory-stick", "RAM", size(m.ram)) +
    (T.ssd == null ? "" : part("hard-drive", "SSD", temp(T.ssd, "ssd")));
}

/** the history of the last minutes; without it (its service is off) the readings of now still show */
async function pastReadings(minutes) {
  try {
    return await get("/api/history?minutes=" + minutes);
  } catch (e) {
    if (!(e instanceof ApiError)) throw e;
    return {points: [], error: "no history: " + e.message};
  }
}

/** read the machine again; its history only when it can be seen (or is about to be) */
async function refresh(history = open) {
  const asked = range;
  try {
    const [m, h] = await Promise.all([get("/api/hardware"), history ? pastReadings(asked) : null]);
    if (h && asked === range) {
      points = h.points;
      $("#hw-from").textContent = points.length ? `from ${range > 1440 ? shortDt(points[0].t) : clock(points[0].t)} to now` : h.error ?? "no readings in this time";
    }
    $("#hw-now").innerHTML = line(m);
    $("#hw-cards").innerHTML = cards(m);
  } catch (e) {
    if (!(e instanceof ApiError)) throw e;
    $("#hw-now").textContent = "no hardware readings";
    $("#hw-cards").innerHTML = errorHtml(e);
  }
}

function set(isOpen, isPinned) {
  clearTimeout(timer);
  open = isOpen;
  pinned = isPinned;
  $("#hw").classList.toggle("open", open);
  $("#hw-line").setAttribute("aria-expanded", open);
  $("#hw-hint").textContent = !open ? "" : pinned ? "click to close" : "click to keep open";
}

export function initHardware() {
  const bar = $("#hw"), ranges = $("#hw-range");
  const mouse = f => e => { if (e.pointerType === "mouse") { clearTimeout(timer); f(); } };   // a tap is a click, below
  bar.addEventListener("pointerenter", mouse(() => {
    if (open) return;
    refresh(true);
    timer = setTimeout(() => set(true, false), REST);
  }));
  bar.addEventListener("pointerleave", mouse(() => { if (!pinned) timer = setTimeout(() => set(false, false), LINGER); }));
  $("#hw-line").onclick = () => { set(!pinned, !pinned); if (open) refresh(); };
  document.addEventListener("keydown", e => { if (e.key === "Escape" && open) set(false, false); });
  ranges.innerHTML = Object.entries(RANGE).map(([k, l]) => `<button type="button" data-minutes="${k}">${l}</button>`).join("");
  const paint = () => $$("#hw-range button").forEach(b => {
    b.classList.toggle("on", +b.dataset.minutes === range);
    b.setAttribute("aria-pressed", +b.dataset.minutes === range);
  });
  ranges.onclick = e => {
    const b = e.target.closest("button");
    if (b) { range = +b.dataset.minutes; paint(); refresh(); }
  };
  paint();
  refresh(true);
  setInterval(() => { if (!document.hidden) refresh(); }, EVERY);
}
