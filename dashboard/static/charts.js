/* SVG widgets: gauge, horizontal and vertical bars, line chart, quality-vs-speed scatter. They only draw what they are given. */
import {esc, fmt, pct} from "./format.js";
import {PARETO_TIP, XMETRIC, XMETRIC_OPTION} from "./labels.js";

export const COLORS = ["#0a84ff", "#30d158", "#ff9f0a", "#ff453a", "#bf5af2", "#64d2ff", "#ff375f", "#a2845e", "#8e8e93", "#ffd60a"];
/** heat colour of a score or share: green high, red low, grey unknown */
export const heat = v => v == null ? "var(--h0)" : v >= .85 ? "var(--h1)" : v >= .6 ? "var(--h2)" : v >= .4 ? "var(--h3)" : v >= .2 ? "var(--h4)" : "var(--h5)";
/** the same bands as solid colours, for bars (a cell's colour is see-through to keep its text readable) */
export const solid = v => heat(v).replace("--h", "--s");
export const level = (f, warn = .7, bad = .9) => f >= bad ? "var(--bad)" : f >= warn ? "var(--warn)" : "var(--good)";

export function gauge(v, max, warn = .7, bad = .9) {
  const f = Math.max(0, Math.min(1, (v || 0) / max)), a = Math.PI * (1 - f), x = 60 + 48 * Math.cos(a), y = 62 - 48 * Math.sin(a);
  return `<svg viewBox="0 0 120 80" width="100%" style="max-width:190px" role="img" aria-label="${v == null ? "no reading" : fmt(v, v < 10 ? 1 : 0)} of ${fmt(max)}">
    <path d="M12 62 A48 48 0 0 1 108 62" style="stroke:var(--grid)" stroke-width="10" fill="none" stroke-linecap="round"/>
    ${f > 0 ? `<path d="M12 62 A48 48 0 0 1 ${x.toFixed(1)} ${y.toFixed(1)}" style="stroke:${level(f, warn, bad)}" stroke-width="10" fill="none" stroke-linecap="round"/>` : ""}
    <text x="60" y="58" text-anchor="middle" style="fill:var(--text);font-size:17px;font-weight:650">${v == null ? "–" : fmt(v, v < 10 ? 1 : 0)}</text></svg>`;
}

/** items: [{k: label, v: value}]. Every bar carries its value as text. An item with `sub` (items of the same shape) is a
    row that folds them out, with the number of them beside its label; `id` names it (data-id) and `open` shows it folded
    out. `tip`: the tooltip when it is not the label; `icons` (markup) follow the label. */
export function hbars(items, {fmtv = x => fmt(x, 1), color = () => COLORS[0]} = {}) {
  const m = Math.max(...items.flatMap(i => [i, ...(i.sub ?? [])]).map(i => i.v || 0), 1e-9);
  const row = (it, i, cls = "") => `<div class="hbar ${cls}"><span class="k" title="${esc(it.tip ?? it.k)}"><span>${esc(it.k)}</span>${it.icons ?? ""}${it.sub ? `<b title="${it.sub.length} variants">${it.sub.length}</b>` : ""}</span>
    <div class="bar"><i style="width:${100 * (it.v || 0) / m}%;background:${color(i, it)}"></i></div>
    <span class="n">${fmtv(it.v)}</span></div>`;
  const rows = items.map((it, i) => it.sub ? `<details class="hfold" data-id="${esc(it.id)}" ${it.open ? "open" : ""}><summary>${row(it, i)}</summary>
    ${it.sub.map(x => row(x, i, "sub")).join("")}</details>` : row(it, i)).join("");
  return items.some(it => it.sub) ? `<div class="hfolds">${rows}</div>` : rows;
}

/** one colour per series of a chart whose series are told apart by it (style.css: --c1..), given in this order */
export const SERIES = ["var(--c1)", "var(--c2)", "var(--c3)", "var(--c4)", "var(--c5)", "var(--c6)", "var(--c7)", "var(--c8)"];

/** series [{name, pts: [[position, y]], area, color}]. A point without a y breaks the line. dots: a marker on every point,
    with tip(series, point) as its tooltip. */
export function line(series, {h = 200, w = 640, yfmt = x => fmt(x), labels = [], ymax = null, colors = COLORS, dots = false,
  tip = null, legend = true, label = null} = {}) {
  const W = w, H = h, p = [34, 10, 22, 44], all = series.flatMap(s => s.pts.map(q => q[1] || 0));
  const n = Math.max(labels.length, ...series.map(s => s.pts.length ? s.pts[s.pts.length - 1][0] + 1 : 0), 1);
  const ym = ymax ?? Math.max(...all, 1e-9), X = i => p[3] + (W - p[1] - p[3]) * (n < 2 ? .5 : i / (n - 1)), Y = v => H - p[2] - (H - p[0] - p[2]) * (v || 0) / ym;
  let g = "";
  for (let k = 0; k <= 4; k++) {
    const v = ym * k / 4;
    g += `<line x1="${p[3]}" x2="${W - p[1]}" y1="${Y(v)}" y2="${Y(v)}" style="stroke:var(--grid)"/><text x="${p[3] - 6}" y="${Y(v) + 4}" text-anchor="end">${yfmt(v)}</text>`;
  }
  const step = Math.ceil(labels.length / 8);
  labels.forEach((l, i) => { if (i % step === 0) g += `<text x="${X(i)}" y="${H - 6}" text-anchor="middle">${esc(l)}</text>`; });
  series.forEach((s, j) => {
    const pts = s.pts.filter(q => q[1] != null), c = s.color ?? colors[j];
    if (!pts.length) return;
    const d = s.pts.map((q, i) => q[1] == null ? "" : `${i && s.pts[i - 1][1] != null ? "L" : "M"}${X(q[0]).toFixed(1)} ${Y(q[1]).toFixed(1)}`).join(" ");
    if (s.area) g += `<path d="${d} L${X(pts[pts.length - 1][0])} ${Y(0)} L${X(pts[0][0])} ${Y(0)}Z" style="fill:${c}" opacity=".15"/>`;
    g += `<path d="${d}" style="stroke:${c}" stroke-width="2" stroke-linejoin="round" fill="none">${dots ? "" : `<title>${esc(s.name)}: now ${yfmt(pts[pts.length - 1][1])}</title>`}</path>`;
  });
  if (dots) series.forEach((s, j) => s.pts.filter(q => q[1] != null).forEach(q => {
    const at = `cx="${X(q[0]).toFixed(1)}" cy="${Y(q[1]).toFixed(1)}"`;
    g += `<g><title>${esc(tip ? tip(s, q) : `${s.name}: ${yfmt(q[1])}`)}</title><circle ${at} r="11" fill="transparent"/>
      <circle ${at} r="4.5" style="fill:${s.color ?? colors[j]};stroke:var(--panel)" stroke-width="2"/></g>`;
  }));
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="${esc(label ?? series.map(s => s.name).join(", "))}">${g}</svg>` +
    (legend && series.length > 1 ? `<div class="tag">${series.map((s, j) => `<span style="color:${s.color ?? colors[j]}">●</span> ${esc(s.name)}`).join(" &nbsp; ")}</div>` : "");
}

export function vbars(items, {h = 200, yfmt = x => fmt(x), title = ""} = {}) {
  const W = 640, H = h, p = [14, 10, 22, 44], ym = Math.max(...items.map(i => i.v || 0), 1e-9), bw = (W - p[1] - p[3]) / Math.max(items.length, 1);
  let g = "";
  for (let k = 0; k <= 4; k++) {
    const y = H - p[2] - (H - p[0] - p[2]) * k / 4;
    g += `<line x1="${p[3]}" x2="${W - p[1]}" y1="${y}" y2="${y}" style="stroke:var(--grid)"/><text x="${p[3] - 6}" y="${y + 4}" text-anchor="end">${yfmt(ym * k / 4)}</text>`;
  }
  const step = Math.ceil(items.length / 10);
  items.forEach((it, i) => {
    const bh = (H - p[0] - p[2]) * (it.v || 0) / ym, x = p[3] + i * bw;
    g += `<rect x="${x + bw * .15}" y="${H - p[2] - bh}" width="${bw * .7}" height="${bh}" rx="4" fill="${COLORS[0]}"><title>${esc(it.k)}: ${yfmt(it.v)}</title></rect>`;
    if (i % step === 0) g += `<text x="${x + bw / 2}" y="${H - 6}" text-anchor="middle">${esc(it.k)}</text>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="${esc(title)}">${g}</svg>`;
}

/** the points no other point beats: none is at least as good on both axes and better on one. Best x first, so quality rises along it. */
export function frontier(pts, lower) {
  const gain = (a, b) => lower ? b.x - a.x : a.x - b.x;   // above 0 when a has the better x
  const beats = (a, b) => gain(a, b) >= 0 && a.y >= b.y && (gain(a, b) > 0 || a.y > b.y);
  return pts.filter(q => !pts.some(o => beats(o, q))).sort((a, b) => gain(b, a));
}

/** round values for a log axis: the steps people read durations in, or 1-2-5 */
const SECONDS = [.1, .2, .5, 1, 2, 5, 10, 20, 30, 60, 120, 300, 600, 1200, 1800, 3600, 7200, 18000, 36000, 86400];
const ONE_TWO_FIVE = Array.from({length: 30}, (_, i) => [1, 2, 5][i % 3] * 10 ** (Math.floor(i / 3) - 1));

/** the ticks of a log axis around xs: the last round value below them, those between, the first above (past the list: the value itself with some room) */
export function logTicks(xs, unit) {
  const all = unit === "seconds" ? SECONDS : ONE_TWO_FIVE, min = Math.min(...xs) * .95, max = Math.max(...xs) * 1.05;
  return [all.findLast(v => v < min) ?? min, ...all.filter(v => v >= min && v <= max), all.find(v => v > max) ?? max];
}

/** one colour per model of the quality vs speed chart, told apart on both themes; past the last they start again (the
    number of a dot says which entry it is, so colour is never the only sign) */
const DOTS = ["#2a78d6", "#e8590c", "#0f9d58", "#d6336c", "#7048e8", "#eda100", "#0c8599", "#e03131", "#8c6d46",
  "#74b816", "#ae3ec9", "#22b8cf", "#868e96", "#f783ac"];
const slots = new Map();   // model -> its place in DOTS, given once while the page is open, so no board repaints it

/** black or white, whichever reads on the colour */
function ink(hex) {
  const [r, g, b] = [1, 3, 5].map(i => (parseInt(hex.slice(i, i + 2), 16) / 255) ** 2.2);
  return .2126 * r + .7152 * g + .0722 * b > .3 ? "#000" : "#fff";
}

/** the style of each entry's dot, by its model: variants of one model share its colour */
export function dotStyles(models) {
  return models.map(m => {
    if (!slots.has(m)) slots.set(m, slots.size);
    const c = DOTS[slots.get(m) % DOTS.length];
    return `--c:${c};--ink:${ink(c)}`;
  });
}

/** quality (y, 0..1) against a speed measure, as a chart with the list of the models beside it (below it where there is
    no room). points are [{k: label, m: model, y, x, icons, pale}] and metric a key of XMETRIC. The list has every model, best quality
    first: its number and colour in the chart, its name with `icons` (markup), its score as a bar and both values. `pale`:
    why the score is not final; its bar is drawn pale and says why. A model without this measure is in the list only.
    Score over duration is curves.js. Each model has its own colour, shared by its variants: a full dot on the Pareto frontier, a ring if not. Pointing at a
    dot or its row marks both (wireScatter). The Pareto frontier is drawn as pale steps; pointing at it marks it and dims
    the models that are not on it, in the chart and in the list (style.css). */
export function scatter(pts, metric, fmtx) {
  if (!pts.length) return `<p class="muted">No model variant shown has a score yet.</p>`;
  pts = [...pts].sort((a, b) => b.y - a.y);
  const style = dotStyles(pts.map(q => q.m ?? q.k)), all = pts.map((q, i) => ({...q, i, style: style[i]})), on = all.filter(q => q.x > 0);
  const best = new Set(frontier(on, XMETRIC[metric].lower));
  return `<div class="scatter"><div>${on.length ? plot(on, best, metric, fmtx) : `<p class="muted">No model variant shown has this measure yet.</p>`}</div>
    <div>${keyList(all, XMETRIC_OPTION[metric], q => q.x > 0 ? fmtx(q.x) : "–", q => best.has(q))}</div></div>`;
}

/** the list beside a chart: every entry with its number, name, score as a bar and `value` under `heading`. full: its number is
    on a dot, not a ring; name: the markup of its name */
export function keyList(all, heading, value, full = () => true, name = q => `<span title="${esc(q.k)}">${esc(q.k)}</span>`) {
  const row = q => `<li data-pt="${q.i}" class="${full(q) ? "" : "dim"}" style="${q.style}">${badge(q.i + 1, full(q))}
    <span class="k">${name(q)}${q.icons ?? ""}</span>
    <div class="bar${q.pale ? " pale" : ""}"${q.pale ? ` title="${esc(q.pale)}"` : ""}><i style="width:${100 * q.y}%;background:${solid(q.y)}"></i></div>
    <span class="n">${pct(q.y)}</span><span class="n x">${value(q)}</span></li>`;
  return `<div class="pthead"><span>model variant</span><span>score</span><span class="n x">${heading}</span></div><ol class="ptkey">${all.map(row).join("")}</ol>`;
}

/** an entry's number in the list, drawn like its dot in the chart: SVG places the digits the same at every zoom, a line of
    HTML text in so small a circle does not. A ring is inset by half its width. */
const badge = (n, full) => `<svg class="no" viewBox="0 0 18 18" width="18" height="18"><circle cx="9" cy="9" r="${full ? 9 : 7.75}"/><text x="9" y="12.5" text-anchor="middle">${n}</text></svg>`;

/** the chart of scatter(): pts best quality first, each with its number (i) and style. Both axes fit the points, so
    quality need not start at 0. */
function plot(pts, best, metric, fmtx) {
  const M = XMETRIC[metric], W = 640, H = 340, p = [14, 14, 34, 52];
  const xs = pts.map(q => q.x), ticks = M.log ? logTicks(xs, M.unit) : [0, 1, 2, 3, 4].map(k => Math.max(...xs) * 1.08 * k / 4);
  const T = v => M.log ? Math.log10(v) : v, lo = T(ticks[0]), hi = T(ticks.at(-1));
  const y0 = Math.max(0, Math.floor(pts.at(-1).y * 10 - .3)), y1 = Math.min(10, Math.ceil(pts[0].y * 10 + .3));   // in tenths
  const X = v => p[3] + (W - p[1] - p[3]) * (T(v) - lo) / (hi - lo), Y = v => H - p[2] - (H - p[0] - p[2]) * (v * 10 - y0) / (y1 - y0);
  let g = "";
  for (let k = y0; k <= y1; k += y1 - y0 > 5 ? 2 : 1) g += `<line x1="${p[3]}" x2="${W - p[1]}" y1="${Y(k / 10)}" y2="${Y(k / 10)}" style="stroke:var(--grid)"/><text x="${p[3] - 6}" y="${Y(k / 10) + 4}" text-anchor="end">${k * 10}%</text>`;
  let free = 0;   // where the next tick label may start
  ticks.forEach((v, i) => {
    const x = X(v), last = i === ticks.length - 1;
    g += `<line x1="${x}" x2="${x}" y1="${p[0]}" y2="${H - p[2]}" style="stroke:var(--grid2)"/>`;
    if (x < free) return;
    g += `<text x="${last ? W - 2 : x}" y="${H - 18}" text-anchor="${last ? "end" : "middle"}">${fmtx(v)}</text>`;
    free = x + 38;
  });
  g += `<text x="${W / 2}" y="${H - 4}" text-anchor="middle">${M.label}</text>`;
  const P = pts.map(q => ({i: q.i, x: X(q.x), y: Y(q.y), style: q.style, dim: !best.has(q), tip: `${q.k}: ${pct(q.y)}, ${fmtx(q.x)}${best.has(q) ? ", on the Pareto frontier" : ""}`}));
  // the frontier: from the axis up to the best x, then level to the next model's x and up to its quality, on to the worse end
  const steps = [...best].map((q, i) => i ? `H${X(q.x).toFixed(1)} V${Y(q.y).toFixed(1)}` : `M${X(q.x).toFixed(1)} ${H - p[2]} V${Y(q.y).toFixed(1)}`).join(" ");
  const path = `${steps} H${M.lower ? W - p[1] : p[3]}`;   // drawn twice: the line, and a wider unseen one that is easy to point at
  g += `<g class="pareto"><title>${esc(PARETO_TIP)}</title><path class="line" d="${path}"/><path class="hit" d="${path}"/></g>`;
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Quality against ${esc(M.label)}">${g}${numbered(P, W, H, p)}</svg>`;
}

/** dots with their number inside. Dots that would cover each other move apart; one that moved keeps a line to its true place. */
function numbered(P, W, H, p) {
  const R = 8.5, gap = 2 * R + 1, at = P.map(d => ({x: d.x, y: d.y}));
  for (let round = 0, moved = true; moved && round < 200; round++) {
    moved = false;
    for (let i = 0; i < at.length; i++) for (let j = i + 1; j < at.length; j++) {
      const a = at[i], b = at[j], dx = b.x - a.x, dy = b.y - a.y, dist = Math.hypot(dx, dy);
      if (dist >= gap - .1) continue;
      const push = (gap - dist) / 2, ux = dist ? dx / dist : 0, uy = dist ? dy / dist : 1;   // the same place: one up, one down
      a.x -= ux * push; a.y -= uy * push; b.x += ux * push; b.y += uy * push;
      moved = true;
    }
    at.forEach(a => { a.x = Math.min(W - p[1], Math.max(p[3], a.x)); a.y = Math.min(H - p[2] - R, Math.max(R + 1, a.y)); });
  }
  const from = P.map((d, i) => Math.hypot(at[i].x - d.x, at[i].y - d.y) < 3 ? "" :
    `<line x1="${d.x}" y1="${d.y}" x2="${at[i].x}" y2="${at[i].y}" style="stroke:var(--muted)"/><circle cx="${d.x}" cy="${d.y}" r="2" style="fill:var(--text)"/>`).join("");
  // the best is drawn last, on top
  return from + P.map((d, i) => `<g class="pt ${d.dim ? "dim" : ""}" data-pt="${d.i}" style="${d.style}"><title>${esc(d.tip)}</title><circle cx="${at[i].x}" cy="${at[i].y}" r="${R}"/><text x="${at[i].x}" y="${at[i].y + 3.5}" text-anchor="middle">${d.i + 1}</text></g>`).reverse().join("");
}

/** pointing at a numbered dot or at its row in the list marks both */
export function wireScatter(root) {
  root.addEventListener("mouseover", e => {
    const on = e.target.closest(".scatter [data-pt]");
    root.querySelectorAll(".scatter [data-pt].on").forEach(x => { if (x.dataset.pt !== on?.dataset.pt) x.classList.remove("on"); });
    on?.closest(".scatter").querySelectorAll(`[data-pt="${on.dataset.pt}"]`).forEach(x => x.classList.add("on"));
  });
}

/** a metric history line with its area, for the hardware bar. pts: [index, value] of the points that have a value, on an
    axis of 0 to n. Where an index is missing there were no readings: a grey dashed line without area
    runs at `rest`, the value taken for that time. */
export function sparkline(pts, n, max, color, h, rest) {
  const W = 300, X = i => (W * i / n).toFixed(1), Y = y => (h - 2 - (h - 4) * Math.min(y, max) / max).toFixed(1);
  const parts = [];
  pts.forEach((q, i) => { if (i && q[0] === pts[i - 1][0] + 1) parts.at(-1).push(q); else parts.push([q]); });
  // a part of one point gets a short dash, or it would not show
  const lines = parts.map(p => `M${p.map(q => `${X(q[0])} ${Y(q[1])}`).join(" L")}${p.length > 1 ? "" : " h1"}`);
  const at = q => `${X(q[0])} ${Y(q[1])}`;
  const gap = (a, b) => `M${a ? `${at(a)} L` : ""}${at([a ? a[0] : 0, rest])} L${at([b ? b[0] : n, rest])}${b ? ` L${at(b)}` : ""}`;
  const holes = parts.slice(1).map((p, i) => [parts[i].at(-1), p[0]]);
  if (pts[0][0] > 0) holes.unshift([null, pts[0]]);
  if (pts.at(-1)[0] < n) holes.push([pts.at(-1), null]);
  const gaps = holes.map(([a, b]) => gap(a, b)).join(" ");
  const area = parts.map((p, i) => `${lines[i]} V${h} H${X(p[0][0])}Z`).join(" ");
  return `<svg viewBox="0 0 ${W} ${h}" width="100%" height="${h}" preserveAspectRatio="none" class="msp" aria-hidden="true">
    <path d="${area}" style="fill:${color};opacity:.12"/>
    ${gaps && `<path d="${gaps}" fill="none" style="stroke:var(--muted);opacity:.6" stroke-width="1" stroke-dasharray="3 3" vector-effect="non-scaling-stroke"/>`}
    <path d="${lines.join(" ")}" fill="none" style="stroke:${color}" stroke-width="1.6" vector-effect="non-scaling-stroke" stroke-linejoin="round"/></svg>`;
}
