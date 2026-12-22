/* SVG widgets: gauge, horizontal and vertical bars, line chart, quality-vs-speed scatter. They only draw what they are given. */
import {esc, fmt, pct} from "./format.js";
import {XMETRIC} from "./labels.js";

export const COLORS = ["#0a84ff", "#30d158", "#ff9f0a", "#ff453a", "#bf5af2", "#64d2ff", "#ff375f", "#a2845e", "#8e8e93", "#ffd60a"];
/** heat colour of a score or share: green high, red low, grey unknown */
export const heat = v => v == null ? "var(--h0)" : v >= .85 ? "var(--h1)" : v >= .6 ? "var(--h2)" : v >= .4 ? "var(--h3)" : v >= .2 ? "var(--h4)" : "var(--h5)";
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
    out. `tip`: the tooltip when it is not the label. */
export function hbars(items, {max = null, fmtv = x => fmt(x, 1), color = () => COLORS[0]} = {}) {
  const m = max ?? Math.max(...items.flatMap(i => [i, ...(i.sub ?? [])]).map(i => i.v || 0), 1e-9);
  const row = (it, i, cls = "") => `<div class="hbar ${cls}"><span class="k" title="${esc(it.tip ?? it.k)}"><span>${esc(it.k)}</span>${it.sub ? `<b title="${it.sub.length} variants">${it.sub.length}</b>` : ""}</span>
    <div class="bar"><i style="width:${100 * (it.v || 0) / m}%;background:${color(i, it)}"></i></div>
    <span class="n">${fmtv(it.v)}</span></div>`;
  const rows = items.map((it, i) => it.sub ? `<details class="hfold" data-id="${esc(it.id)}" ${it.open ? "open" : ""}><summary>${row(it, i)}</summary>
    ${it.sub.map(x => row(x, i, "sub")).join("")}</details>` : row(it, i)).join("");
  return items.some(it => it.sub) ? `<div class="hfolds">${rows}</div>` : rows;
}

export function line(series, {h = 200, yfmt = x => fmt(x), labels = [], ymax = null, colors = COLORS} = {}) {
  const W = 640, H = h, p = [34, 10, 22, 44], all = series.flatMap(s => s.pts.map(q => q[1] || 0));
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
    if (!s.pts.length) return;
    const d = s.pts.map((q, i) => `${i ? "L" : "M"}${X(q[0]).toFixed(1)} ${Y(q[1]).toFixed(1)}`).join(" ");
    if (s.area) g += `<path d="${d} L${X(s.pts[s.pts.length - 1][0])} ${Y(0)} L${X(s.pts[0][0])} ${Y(0)}Z" fill="${colors[j]}" opacity=".15"/>`;
    g += `<path d="${d}" stroke="${colors[j]}" stroke-width="2" stroke-linejoin="round" fill="none"><title>${esc(s.name)}: now ${yfmt(s.pts[s.pts.length - 1][1])}</title></path>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="${esc(series.map(s => s.name).join(", "))}">${g}</svg>` +
    (series.length > 1 ? `<div class="tag">${series.map((s, j) => `<span style="color:${colors[j]}">●</span> ${esc(s.name)}`).join(" &nbsp; ")}</div>` : "");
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

/** quality (y, 0..1) against a speed measure: points are [{k: label, y, x}] and metric a key of XMETRIC; labels are moved until none overlaps */
export function scatter(pts, metric, fmtx) {
  const M = XMETRIC[metric], W = 640, H = 280, p = [14, 14, 34, 52];
  pts = pts.filter(q => q.x > 0);
  const xs = pts.map(q => q.x), T = v => M.log ? Math.log10(v) : v;
  const lo = M.log ? Math.floor(T(Math.min(...xs, 1))) : 0;
  let hi = M.log ? Math.ceil(T(Math.max(...xs, 10))) : Math.max(...xs, 1) * 1.08;
  if (hi <= lo) hi = lo + 1;
  const X = v => p[3] + (W - p[1] - p[3]) * (T(v) - lo) / (hi - lo), Y = v => H - p[2] - (H - p[0] - p[2]) * v;
  let g = "";
  for (let k = 0; k <= 4; k++) g += `<line x1="${p[3]}" x2="${W - p[1]}" y1="${Y(k / 4)}" y2="${Y(k / 4)}" style="stroke:var(--grid)"/><text x="${p[3] - 6}" y="${Y(k / 4) + 4}" text-anchor="end">${k * 25}%</text>`;
  const ticks = M.log ? Array.from({length: hi - lo + 1}, (_, i) => 10 ** (lo + i)) : [0, 1, 2, 3, 4].map(k => hi * k / 4);
  ticks.forEach(v => g += `<line x1="${X(v || 1e-9)}" x2="${X(v || 1e-9)}" y1="${p[0]}" y2="${H - p[2]}" style="stroke:var(--grid2)"/>` +
    `<text x="${M.log ? X(v) : p[3] + (W - p[1] - p[3]) * v / hi}" y="${H - 18}" text-anchor="middle">${fmtx(v)}</text>`);
  g += `<text x="${W / 2}" y="${H - 2}" text-anchor="middle">${M.label}</text>`;
  const P = pts.map((q, i) => ({q, i, x: M.log ? X(q.x) : p[3] + (W - p[1] - p[3]) * q.x / hi, y: Y(q.y || 0), t: q.k.slice(0, 30)}));
  const boxes = P.map(d => ({x0: d.x - 8, x1: d.x + 8, y0: d.y - 8, y1: d.y + 8})), hit = b => boxes.some(o => b.x0 < o.x1 && b.x1 > o.x0 && b.y0 < o.y1 && b.y1 > o.y0);
  let dots = "", labels = "";
  P.forEach(d => dots += `<circle cx="${d.x}" cy="${d.y}" r="7" fill="${COLORS[d.i % COLORS.length]}" opacity=".9" style="stroke:var(--panel)" stroke-width="1.5"><title>${esc(d.q.k)}: ${pct(d.q.y)}, ${fmtx(d.q.x)}</title></circle>`);
  [...P].sort((a, b) => a.y - b.y).forEach(d => {   // try right, left, then step up and down until the box hits no other label or dot
    const w = d.t.length * 6.1 + 4;
    let pick = null;
    for (const dy of [0, 14, -14, 28, -28, 42, -42, 56, -56, 70, -70]) {
      for (const side of [1, -1]) {
        const lx = side > 0 ? d.x + 11 : d.x - 11 - w, ly = d.y + dy, b = {x0: lx, x1: lx + w, y0: ly - 9, y1: ly + 5};
        if (b.x0 < p[3] || b.x1 > W - 2 || b.y0 < 0 || b.y1 > H - p[2]) continue;
        if (!hit(b)) { pick = {b, lx, ly, side}; break; }
      }
      if (pick) break;
    }
    if (!pick) { const lx = d.x + 11; pick = {b: {x0: lx, x1: lx + w, y0: d.y - 9, y1: d.y + 5}, lx, ly: d.y + 4, side: 1}; }
    boxes.push(pick.b);
    if (Math.abs(pick.ly - d.y) > 1) labels += `<line x1="${d.x}" y1="${d.y}" x2="${pick.side > 0 ? pick.lx : pick.lx + w}" y2="${pick.ly - 3}" style="stroke:var(--muted)" stroke-width="1"/>`;
    labels += `<text x="${pick.lx + 2}" y="${pick.ly + (pick.ly === d.y ? 4 : 0)}" style="fill:var(--text)">${esc(d.t)}</text>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Quality against ${esc(M.label)}">${g}${labels}${dots}</svg>`;
}

/** a metric history line with its area, for the Live cards */
export function sparkline(pts, n, max, color, h) {
  const W = 300, X = i => W * i / n, Y = y => h - 2 - (h - 4) * Math.min(y, max) / max;
  const d = pts.map((q, i) => `${i ? "L" : "M"}${X(q[0]).toFixed(1)} ${Y(q[1]).toFixed(1)}`).join(" ");
  return `<svg viewBox="0 0 ${W} ${h}" width="100%" height="${h}" preserveAspectRatio="none" class="msp" aria-hidden="true">
    <path d="${d} L${X(pts[pts.length - 1][0])} ${h} L${X(pts[0][0])} ${h}Z" style="fill:${color};opacity:.12"/>
    <path d="${d}" fill="none" style="stroke:${color}" stroke-width="1.6" vector-effect="non-scaling-stroke" stroke-linejoin="round"/></svg>`;
}
