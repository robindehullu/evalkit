/* Score over duration: a line per model variant, the score it reaches (y) when an answer only counts if it finished within x.
   evalkit/curve.py makes the steps and says who leads where; this file draws them and reads values off them. Colour is the
   model, the number is the one in the list, and variants of one model differ by the style of their line. Pointing at the chart
   marks the section of whoever leads there and says the best scores; pointing at a line or its row keeps that model in
   colour, and a click keeps it so. */
import {dotStyles, keyList, logTicks} from "./charts.js";
import {dur, esc, fmt} from "./format.js";
import {WORD} from "./labels.js";

const W = 640, H = 400, P = {top: 26, right: 14, bottom: 66, left: 44}, DASH = ["", "8 4", "2 3", "10 3 2 3"];
let shown = null, pinned = null, at = null;   // what is drawn; the model kept in colour; where the keyboard points (0..1)

/** the score of a curve within t seconds */
const read = (steps, t) => { let y = 0; for (const [x, v] of steps) { if (x > t) break; y = v; } return y; };
const pct1 = y => fmt(100 * y, 1) + "%";

/** points: [{k: label, m: model, y: score, config, curve, within, icons, pale, partial}], partial: it has answers missing, so it leads nowhere; leads: the server's sections; within: the limit
    in seconds or null */
export function curves(points, leads, within) {
  shown = null;
  if (!points.length) return `<p class="muted">No model variant shown has a score yet.</p>`;
  points = [...points].sort((a, b) => b.y - a.y);
  const style = dotStyles(points.map(q => q.m ?? q.k)), nth = {};
  const all = points.map((q, i) => {
    const m = q.m ?? q.k;
    nth[m] = (nth[m] ?? -1) + 1;
    return {...q, m, i, style: style[i], dash: DASH[nth[m] % DASH.length]};
  });
  const on = all.filter(q => q.curve?.length);
  if (!all.some(q => q.m === pinned)) pinned = null;
  const name = q => `<svg class="dash" viewBox="0 0 24 6" width="24" height="6" aria-hidden="true"><line x2="24" y1="3" y2="3" stroke-dasharray="${q.dash}"/></svg>`
    + `<button type="button" class="pin" data-pin="${esc(q.m)}" aria-pressed="${q.m === pinned}" title="${esc(q.k)}. ${esc(WORD.pinTip)}">${esc(q.k)}</button>`;
  return `<div class="scatter curves"><div>${on.length ? chart(on, leads, within) : `<p class="muted">No model variant shown has a duration for every answer.</p>`}</div>
    <div>${keyList(all, within ? `in ${dur(within)}` : "", q => !within ? "" : q.within == null ? "–" : pct1(q.within), () => true, name)}</div></div>`;
}

function chart(on, leads, within) {
  const ticks = logTicks(on.flatMap(q => [q.curve[0][0], q.curve.at(-1)[0]]), "seconds"), lo = Math.log(ticks[0]), hi = Math.log(ticks.at(-1));
  const right = W - P.right, base = H - P.bottom;
  const X = t => P.left + (right - P.left) * (Math.log(Math.min(Math.max(t, ticks[0]), ticks.at(-1))) - lo) / (hi - lo), Y = v => base - (base - P.top) * v;
  const T = x => Math.exp(lo + (hi - lo) * (x - P.left) / (right - P.left));
  const by = Object.fromEntries(on.map(q => [q.config, q]));
  const sections = leads.filter(s => by[s.config]).map(s => ({...s, x0: X(s.from), x1: s.to == null ? right : X(s.to), q: by[s.config]}));
  shown = {on, sections, X, Y, T, right, base};
  let g = sections.map((s, i) => `<rect class="sect" data-sect="${i}" style="${s.q.style}" x="${s.x0}" y="${P.top}" width="${s.x1 - s.x0}" height="${base - P.top}"/>`).join("");
  for (const v of [0, .2, .4, .6, .8, 1]) g += `<line x1="${P.left}" x2="${right}" y1="${Y(v)}" y2="${Y(v)}" style="stroke:var(--grid)"/><text x="${P.left - 6}" y="${Y(v) + 4}" text-anchor="end">${100 * v}%</text>`;
  let free = 0;   // where the next label may start
  ticks.forEach((t, i) => {
    const x = X(t), last = i === ticks.length - 1;
    if (x < free) return;
    g += `<text x="${last ? W - 2 : x}" y="${base + 15}" text-anchor="${last ? "end" : "middle"}">${dur(t)}</text>`;
    free = x + 38;
  });
  g += on.map(q => `<g class="ln" data-m="${esc(q.m)}" style="${q.style}"><path stroke-dasharray="${q.dash}" d="M${P.left} ${base}${q.curve.map(([x, y]) => `H${X(x).toFixed(1)}V${Y(y).toFixed(1)}`).join("")}H${right}"/></g>`).reverse().join("");
  if (within) g += `<line class="limit" x1="${X(within)}" x2="${X(within)}" y1="${P.top}" y2="${base}"><title>${esc(`limit: ${dur(within)}`)}</title></line>`;
  g += strip(sections, base);
  g += places(on, X, Y, right, base).map(({q, x, y}) => `<g class="pt" data-pt="${q.i}" data-m="${esc(q.m)}" style="${q.style}"><title>${esc(q.k)}</title><circle cx="${x}" cy="${y}" r="8.5"/><text x="${x}" y="${y + 3.5}" text-anchor="middle">${q.i + 1}</text></g>`).join("");
  g += `<line class="cursor" y1="${P.top}" y2="${base}" visibility="hidden"/><text x="${(P.left + right) / 2}" y="${H - 4}" text-anchor="middle">${esc(WORD.curveAxis)}</text>`;
  const say = sections.map(s => `${s.q.k} leads from ${dur(s.from)}${s.to == null ? "" : ` to ${dur(s.to)}`}`).join("; ");
  return `<svg class="curve" viewBox="0 0 ${W} ${H}" width="100%" tabindex="0" role="img" aria-label="${esc(`Score over duration. ${say}. Use the arrow keys to read it.`)}">${g}</svg>
    <p class="curveinfo" aria-live="polite" aria-atomic="true">${WORD.curveHint}</p>`;
}

/** who leads where, under the axis: a coloured part per section with its number, and its name where that fits; a dashed line and the
    duration where the lead changes */
function strip(sections, base) {
  let free = 0;
  return sections.map((s, i) => {
    const w = s.x1 - s.x0, full = `${s.q.i + 1} · ${s.q.k}`, text = w > 6.2 * full.length ? full : w > 14 ? s.q.i + 1 : "";
    const tip = `${s.q.k} leads from ${dur(s.from)}${s.to == null ? "" : ` to ${dur(s.to)}`}. ${WORD.leadTip}`;
    let g = `<g class="lead" style="${s.q.style}"><title>${esc(tip)}</title><rect x="${s.x0 + .75}" y="${base + 23}" width="${Math.max(w - 1.5, 1)}" height="15" rx="2"/><text x="${s.x0 + w / 2}" y="${base + 34}" text-anchor="middle">${esc(text)}</text></g>`;
    if (i) {
      g += `<line class="change" x1="${s.x0}" x2="${s.x0}" y1="${P.top - 6}" y2="${base}"/>`;
      if (s.x0 >= free) { g += `<text x="${s.x0}" y="${P.top - 11}" text-anchor="middle">${dur(s.from)}</text>`; free = s.x0 + 44; }
    }
    return g;
  }).join("");
}

/** where each line carries its number: the place along it that is furthest from the other numbers and lines */
function places(on, X, Y, right, base) {
  const xs = Array.from({length: 45}, (_, i) => P.left + 14 + (right - P.left - 28) * i / 44), done = [];
  const ys = on.map(q => xs.map(x => Y(read(q.curve, shown.T(x)))));
  on.forEach((q, i) => {
    let best = null;
    xs.forEach((x, j) => {
      const y = ys[i][j];
      if (y > base - 12) return;
      const lines = Math.min(24, ...ys.map((o, k) => k === i ? 24 : Math.abs(o[j] - y)));
      const numbers = Math.min(60, ...done.map(d => Math.hypot(d.x - x, d.y - y)));
      const room = numbers < 19 ? numbers - 100 : lines + numbers / 3;
      if (!best || room > best.room) best = {q, x, y, room};
    });
    if (best) done.push(best);
  });
  return done;
}

/** keep the lines and rows of a model in colour, the rest steps back; null: all */
function focus(box, model) {
  box.classList.toggle("focus", model != null);
  box.querySelectorAll("[data-m]").forEach(e => e.classList.toggle("in", e.dataset.m === model));
  box.querySelectorAll(".ptkey li").forEach(e => e.classList.toggle("in", e.querySelector(".pin").dataset.pin === model));
}

/** point at x (in the drawing's units): mark the section there and say who leads and the best scores */
function point(svg, x) {
  const {on, sections, T, right} = shown;
  x = Math.min(right, Math.max(P.left, x));
  const t = T(x), i = sections.findLastIndex(s => s.from <= t), s = sections[i];
  svg.querySelectorAll(".sect").forEach(e => e.classList.toggle("on", +e.dataset.sect === i));
  const c = svg.querySelector(".cursor");
  c.setAttribute("x1", x); c.setAttribute("x2", x); c.setAttribute("visibility", "visible");
  const top = on.map(q => [q, read(q.curve, t)]).filter(([, y]) => y > 0).sort((a, b) => b[1] - a[1]).slice(0, 3);
  const first = top.find(([q]) => !q.partial), gap = s && first ? first[1] - read(s.q.curve, t) : 0;   // someone else may be ahead by too little to take the lead
  const ahead = gap > 0 ? `${first[0].i + 1} is ahead by ${pct1(gap).replace("%", "")} points here, too little or too briefly to take the lead. ` : "";
  svg.nextElementSibling.innerHTML = (s ? `<b>${esc(s.q.k)} leads from ${dur(s.from)}${s.to == null ? " on" : ` to ${dur(s.to)}`}.</b> ${ahead}` : "No model variant has a score yet. ")
    + `Within ${dur(t)}: ${top.map(([q, y]) => `${q.i + 1} · ${esc(q.k)} ${pct1(y)}${q.partial ? ` (${WORD.incomplete})` : ""}`).join(", ") || "–"}`;
}

/** the model whose line is nearest to (x, y), at most 9 units away */
function near(x, y) {
  let best = null, d = 9;
  for (const q of shown.on) {
    const off = Math.abs(shown.Y(read(q.curve, shown.T(x))) - y);
    if (off < d) { d = off; best = q.m; }
  }
  return best;
}

export function wireCurves(root) {
  const place = (svg, e) => { const r = svg.getBoundingClientRect(), k = W / r.width; return [(e.clientX - r.left) * k, (e.clientY - r.top) * k]; };
  const move = e => {
    const svg = e.target.closest?.("svg.curve");
    if (!svg) return;
    const [x, y] = place(svg, e);
    at = (x - P.left) / (shown.right - P.left);
    point(svg, x);
    focus(svg.closest(".curves"), near(x, y) ?? pinned);
  };
  const pin = (box, model) => {
    pinned = pinned === model ? null : model;
    box.querySelectorAll(".pin").forEach(b => b.setAttribute("aria-pressed", b.dataset.pin === pinned));
    focus(box, pinned);
  };
  root.addEventListener("pointermove", move);
  root.addEventListener("pointerdown", move);
  root.addEventListener("click", e => {
    const row = e.target.closest(".curves .ptkey li"), svg = e.target.closest("svg.curve");
    if (row) pin(row.closest(".curves"), row.querySelector(".pin").dataset.pin);
    else if (svg) { const m = near(...place(svg, e)); if (m != null) pin(svg.closest(".curves"), m); }
  });
  const row = e => e.target.closest?.(".curves .ptkey li");
  for (const over of ["pointerover", "focusin"]) root.addEventListener(over, e => { const li = row(e); if (li) focus(li.closest(".curves"), li.querySelector(".pin").dataset.pin); });
  for (const out of ["pointerout", "focusout"]) root.addEventListener(out, e => {
    const box = e.target.closest?.(".curves");
    if (box && (row(e) || !box.contains(e.relatedTarget))) focus(box, pinned);
  });
  root.addEventListener("keydown", e => {
    const d = {ArrowRight: .02, ArrowLeft: -.02}[e.key], svg = e.target.closest?.("svg.curve");
    if (!d || !svg) return;
    e.preventDefault();
    at = Math.min(1, Math.max(0, at == null ? 0 : at + d));
    point(svg, P.left + at * (shown.right - P.left));
  });
}

/** the page was drawn again: the model kept in colour stays so */
export function restoreCurves(root) {
  const box = root.querySelector(".curves");
  if (box && pinned != null) focus(box, pinned);
}
