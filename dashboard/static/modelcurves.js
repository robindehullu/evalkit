/* The shared tasks board's quality against duration, by model variant and its efforts. Every line, dot and number is one real
   config. A variant (what is loaded: model, size, images) has a main entry, drawn strong; its other efforts show once it is
   selected. Shade is effort: within a variant, the higher the effort the stronger the tint, of its line, its dot, its row and the
   strip of band beside its line, so where two efforts cross the shades change places. Colour is the model, two sizes of one model
   differ by dash. Variants tied for best are in colour, the rest grey; selecting one brings it forward. evalkit/margin.py says who
   is tied and which entry is the main one, evalkit/curve.py who leads where; this file draws. */
import {dotStyles, logTicks} from "./charts.js";
import {dur, esc, fmt} from "./format.js";
import {WORD} from "./labels.js";
import {barState} from "./model.js";

const W = 640, H = 400, P = {top: 26, right: 14, bottom: 66, left: 44}, DASH = ["", "8 4", "2 3"];
const selected = new Set();   // the variants selected (their id): their efforts are open, and the strip says which of those is highest where
let shown = null, hover = null, changed = () => {};
export const isSelected = v => selected.has(v);
export const selectVariant = v => { selected.has(v) ? selected.delete(v) : selected.add(v); changed(); };
const clear = () => { if (selected.size) { selected.clear(); changed(); } };
/** forget the selection, without drawing */
export const dropSelection = () => selected.clear();
/** the configs of the selected variants that have a curve, which the server is asked who leads among */
export const selectedConfigs = b => b ? b.by_variant.variants.filter(v => selected.has(v.id)).flatMap(v => v.settings.map(s => s.config)).filter(c => b.over_duration.curves[c]) : [];
const read = (steps, t) => { let y = 0; for (const [x, v] of steps ?? []) { if (t != null && x > t) break; y = v; } return y; };
const pct1 = y => y == null ? "–" : fmt(100 * y, 1) + "%", pts = y => fmt(100 * y, 1);

/** the colour of a variant: its model's */
export const variantColour = (b, v) => { const ms = [...new Set(b.by_variant.variants.map(q => q.model))].sort(); return dotStyles(ms)[ms.indexOf(v.model)]; };
/** a variant's efforts, lowest first: [{config, effort, x: task duration, shade: 0 to 1 within the variant}] */
export const settingsOf = (b, v) => v.settings.map((s, i, all) => ({...s, x: b.models.find(r => r.config === s.config).task_duration_s, shade: all.length > 1 ? i / (all.length - 1) : 1}));
/** the tint of an effort: from light (lowest) to the full colour (highest) */
export const tint = s => `--t:${Math.round(28 + 72 * s.shade)}%`;

/** b: the board; within: the limit in seconds or null; view: "settings" (dots) or "curve" (score over duration) */
export function modelCurves(b, within, view) {
  const V = Object.fromEntries(b.by_variant.variants.map(v => [v.id, v])), each = f => Object.fromEntries(Object.entries(V).map(([k, v]) => [k, f(v)]));
  const B = {...b.by_variant, picks: each(v => v.main), names: each(v => v.name), model: each(v => v.model)}, main = v => B.rows[B.picks[v]], curves = b.over_duration.curves;
  for (const v of [...selected]) if (!V[v]) selected.delete(v);
  const vs = Object.keys(V).sort((x, y) => (main(y).tied ?? false) - (main(x).tied ?? false) || (main(y).score ?? -1) - (main(x).score ?? -1));
  if (!vs.length) return `<p class="muted">Nothing to compare.</p>`;
  const sure = vs.some(v => main(v).tied != null), style = each(v => variantColour(b, v)), sets = each(v => settingsOf(b, v)), dash = {}, nth = {};
  for (const v of vs) { const m = B.model[v]; nth[m] = (nth[m] ?? -1) + 1; dash[v] = DASH[nth[m] % DASH.length]; }
  // only what has a curve is drawn; the list has every variant
  const drawn = vs.filter(v => curves[B.picks[v]]?.length), asked = selectedConfigs(b), answered = asked.length === B.leads_of.length && asked.every(c => B.leads_of.includes(c));
  shown = {B, b, vs: drawn, within, sure, style, dash, main, curves, sets: each(v => sets[v.id].filter(s => curves[s.config]?.length))};
  shown.leads = !selected.size ? B.leads : answered ? B.leads_selected : [];
  const state = Object.fromEntries(b.configs.map(c => [c.config, c])), icons = c => barState(c, {outdated: state[c]?.out_of_date, incomplete: !state[c]?.complete}).icons;
  const line = (s, v, cls) => `<div class="${cls}" data-row="${esc(s.config)}" title="config ${esc(s.config)}">${cls === "main" ? `<i class="mdot ${B.rows[s.config].tied || !sure ? "" : "ring"}"></i><span class="k">${esc(B.names[v])}${icons(s.config)}</span>` : ""}
    ${s.effort ? `<span class="eff">${sets[v].length > 1 ? `<i class="echip" style="${tint(s)}"></i>` : ""}${esc(s.effort)}</span>` : ""}${cls === "main" && sets[v].length > 1 && !selected.has(v) ? `<span class="neff">${sets[v].length} efforts</span>` : ""}<span class="d">${dur(s.x)}</span><span class="n" data-config="${esc(s.config)}">${pct1(B.rows[s.config].score)}</span></div>`;
  const row = v => {
    const on = selected.has(v), m = sets[v].find(s => s.config === B.picks[v]), rest = sets[v].filter(s => s !== m);
    return `<li class="${on ? "sel" : ""}" data-v="${esc(v)}" style="${style[v]}"><button type="button" aria-pressed="${on}">${line(m, v, "main")}${rest.length && on ? `<div class="sibs">${rest.map(s => line(s, v, "sib")).join("")}</div>` : ""}</button>${on ? `<p class="behind">${behind(v)}</p>` : ""}</li>`;
  };
  const tied = vs.filter(v => main(v).tied), rest = vs.filter(v => main(v).tied === false), open = vs.filter(v => main(v).tied == null), at = within ? ` within ${dur(within)}` : "";
  const list = sure ? `<h4 data-say>${tied.length > 1 ? "Tied for best" : "Best"}${at}</h4><ol>${tied.map(row).join("")}</ol>${rest.length ? `<h4 class="second">Behind</h4><ol>${rest.map(row).join("")}</ol>` : ""}${open.length ? `<h4 class="second" title="${esc(WORD.noVerdictTip)}">${WORD.noVerdict}</h4><ol>${open.map(row).join("")}</ol>` : ""}`
    : `<h4 data-say title="${esc(WORD.noMarginTip)}">Score${at}</h4><ol>${vs.map(row).join("")}</ol>`;
  const efforts = drawn.some(v => shown.sets[v].length > 1), draw = () => view === "curve" ? chart() : map();
  return `<div class="scatter mc"><div>${drawn.length ? draw() : `<p class="muted">No model variant shown has a duration for every answer.</p>`}${efforts && drawn.length ? `<p class="rule">${WORD.effortRule}</p>` : ""}</div><div class="mlist">${selected.size ? `<p class="picked">${selected.size} selected. Click more to compare. <button type="button" class="linkish" data-clear>Clear</button></p>` : ""}${list}</div></div>`;
}

/** in colour: the selected variants, else those tied for best */
const lit = v => selected.size ? selected.has(v) : !shown.sure || shown.main(v).tied;
const open = v => selected.has(v);   // its other efforts are drawn
const back = (a, b) => lit(a) - lit(b);   // the grey ones are drawn first

/** one sentence on how sure the gap to the highest is */
function behind(v) {
  const {B, main, sure} = shown, r = main(v), top = Object.keys(B.picks).find(x => B.picks[x] === B.highest);
  if (r.margin == null) return esc(sure || r.behind == null ? WORD.noVerdictTip : WORD.noMarginTip);
  if (v === top) return "The highest score.";
  return `${pts(r.behind)} points behind ${esc(B.names[top])}, margin about ±${pts(r.margin)}: <b>${r.tied ? "tied" : "behind"}</b>.`;
}

/** places names where they cover nothing yet: text(x, y, words, cls) tries the places around (x, y) */
function labeller(taken) {
  return (x, y, words, cls, places) => {
    const w = words.length * (cls.includes("small") ? 5.4 : 6.3);
    const at = places ?? [[10, 4, "start"], [-10, 4, "end"], [0, -11, "middle"], [0, 20, "middle"], [8, -10, "start"], [8, 18, "start"], [-8, -10, "end"], [-8, 18, "end"]];
    const box = ([dx, dy, k]) => { const l = x + dx - (k === "start" ? 0 : k === "end" ? w : w / 2); return [l, y + dy - 10, l + w, y + dy + 3]; };
    const ok = b => b[0] > P.left && b[2] < W && b[1] > 0 && !taken.some(t => t[0] < b[2] && b[0] < t[2] && t[1] < b[3] && b[1] < t[3]);
    const p = at.find(a => ok(box(a)));
    if (!p && cls.includes("small")) return "";
    const q = p ?? at.find(a => { const b = box(a); return b[0] > P.left && b[2] < W; }) ?? at[1];
    taken.push(box(q));
    return `<text class="nm ${cls}" x="${x + q[0]}" y="${y + q[1]}" text-anchor="${q[2]}">${esc(words)}</text>`;
  };
}
function xaxis(ticks, X, right, y, words, yw) {
  let g = "", free = 0;
  ticks.forEach((t, i) => { const x = X(t), last = i === ticks.length - 1; if (x < free) return; g += `<text x="${last ? W - 2 : x}" y="${y}" text-anchor="${last ? "end" : "middle"}">${dur(t)}</text>`; free = x + 38; });
  return g + `<text x="${(P.left + right) / 2}" y="${yw}" text-anchor="middle">${esc(words)}</text>`;
}

/** every setting as a dot at its task duration and score; a variant's efforts are joined, its main entry is the full-size dot */
function map() {
  const {B, vs, style, sets, sure} = shown, all = vs.flatMap(v => sets[v].filter(s => s.x > 0).map(s => ({...s, v, y: B.rows[s.config].score, main: B.picks[v] === s.config})));
  const ticks = logTicks(all.map(q => q.x), "seconds"), lo = Math.log(ticks[0]), hi = Math.log(ticks.at(-1)), right = W - P.right, base = H - 44;
  const y0 = Math.max(0, Math.floor(Math.min(...all.map(q => q.y)) * 10 - .2) / 10), y1 = Math.min(1, Math.ceil(Math.max(...all.map(q => q.y)) * 10 + .2) / 10);
  const X = t => P.left + (right - P.left) * (Math.log(t) - lo) / (hi - lo), Y = v => base - (base - 14) * (v - y0) / (y1 - y0);
  let g = "";
  for (let v = y0; v < y1 + .001; v += y1 - y0 > .45 ? .2 : .1) g += `<line x1="${P.left}" x2="${right}" y1="${Y(v)}" y2="${Y(v)}" style="stroke:var(--grid)"/><text x="${P.left - 6}" y="${Y(v) + 4}" text-anchor="end">${Math.round(100 * v)}%</text>`;
  g += xaxis(ticks, X, right, base + 16, "task duration (log scale) ← faster", H - 6);
  const label = labeller(all.map(q => [X(q.x) - 6, Y(q.y) - 6, X(q.x) + 6, Y(q.y) + 6])), order = [...vs].sort(back);
  for (const v of order) {
    const q = all.filter(o => o.v === v && (o.main || open(v)));
    g += `<g class="lad ${lit(v) ? "lit" : ""}" data-mark="${esc(v)}" style="${style[v]}">${q.length > 1 ? `<path class="wide" d="M${q.map(o => `${X(o.x).toFixed(1)} ${Y(o.y).toFixed(1)}`).join("L")}"/>` : ""}${[...q].sort((a, b) => a.main - b.main).map(o =>
      `<circle data-cfg="${esc(o.config)}" style="${tint(o)}" class="${o.main ? "main" : "sib"} ${B.rows[o.config].tied || !sure ? "full" : ""}" cx="${X(o.x)}" cy="${Y(o.y)}" r="${o.main ? 6.5 : 4}"><title>${esc(`${B.names[v]} ${o.effort}: ${pct1(o.y)}, ${dur(o.x)} per task`)}</title></circle>`).join("")}</g>`;
  }
  const names = order.reverse(), sizes = m => vs.filter(v => B.model[v] === m).length;
  const short = v => sizes(B.model[v]) > 1 ? B.names[v] : B.names[v].split(" ")[0];   // the size only where it tells two variants apart
  for (const v of names) { const q = all.find(o => o.v === v && o.main); if (q) g += label(X(q.x), Y(q.y), short(v) + (sets[v].length > 1 && lit(v) ? ` ${q.effort}` : ""), lit(v) ? "lit" : ""); }
  for (const v of names.filter(v => lit(v) && open(v))) for (const q of all.filter(o => o.v === v && !o.main)) g += label(X(q.x), Y(q.y), q.effort, "small");
  return `<svg class="mmap" viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Score against task duration, a dot per setting. ${esc(all.map(q => `${B.names[q.v]} ${q.effort} ${pct1(q.y)} in ${dur(q.x)}`).join("; "))}">${g}${HOT}</svg>`;
}

/** score over duration: the main entry's curve strong; its other efforts as subtle lines in a band of the same tint */
function chart() {
  const {B, vs, within, style, dash, sets, curves, main} = shown, mainOf = v => curves[B.picks[v]];
  const ticks = logTicks(vs.flatMap(v => sets[v]).flatMap(s => [Math.max(curves[s.config][0][0], 1), curves[s.config].at(-1)[0]]), "seconds"), lo = Math.log(ticks[0]), hi = Math.log(ticks.at(-1));
  const right = W - P.right, base = H - P.bottom;
  const X = t => P.left + (right - P.left) * (Math.log(Math.min(Math.max(t, ticks[0]), ticks.at(-1))) - lo) / (hi - lo), Y = v => base - (base - P.top) * v, T = x => Math.exp(lo + (hi - lo) * (x - P.left) / (right - P.left));
  const path = c => `M${P.left} ${Y(read(c, ticks[0])).toFixed(1)}${c.filter(s => s[0] > ticks[0]).map(([x, y]) => `H${X(x).toFixed(1)}V${Y(y).toFixed(1)}`).join("")}H${right}`;
  Object.assign(shown, {X, Y, T, right, base, path});
  const bands = v => {   // a strip between each two neighbouring lines, in the shade of the higher effort of the two; every edge is a real line
    const cs = sets[v].map(s => curves[s.config]), xs = [ticks[0], ...new Set(cs.flat().map(s => s[0]).filter(x => x > ticks[0]))].sort((a, b) => a - b), d = sets[v].map(() => "");
    xs.forEach((x, i) => { const a = X(x).toFixed(1), z = (i + 1 < xs.length ? X(xs[i + 1]) : right).toFixed(1), at = cs.map((c, j) => [read(c, x), j]).sort((p, q) => q[0] - p[0] || q[1] - p[1]);
      for (let k = 0; k + 1 < at.length; k++) if (at[k][0] > at[k + 1][0]) d[Math.max(at[k][1], at[k + 1][1])] += `M${a} ${Y(at[k][0]).toFixed(1)}H${z}V${Y(at[k + 1][0]).toFixed(1)}H${a}Z`; });
    return d.map((p, j) => p && `<path class="band" style="${tint(sets[v][j])}" d="${p}"/>`).join("");
  };
  let g = "";
  for (const v of [0, .2, .4, .6, .8, 1]) g += `<line x1="${P.left}" x2="${right}" y1="${Y(v)}" y2="${Y(v)}" style="stroke:var(--grid)"/><text x="${P.left - 6}" y="${Y(v) + 4}" text-anchor="end">${100 * v}%</text>`;
  g += xaxis(ticks, X, right, base + 15, WORD.curveAxis, H - 4);
  const label = labeller([]), order = [...vs].sort(back);
  let names = "";
  g += order.filter(v => sets[v].length > 1 && open(v)).map(v => `<g class="vl ${lit(v) ? "lit" : ""}" data-line="${esc(v)}" style="${style[v]}">${bands(v)}</g>`).join("");   // every band lies behind every line
  g += order.map(v => {
    const sibs = open(v) ? sets[v].filter(s => s.config !== B.picks[v]) : [];
    return `<g class="vl ${lit(v) ? "lit" : ""}" data-line="${esc(v)}" style="${style[v]}">${sibs.length ? `${sibs.map(s => `<path class="sib" style="${tint(s)}" d="${path(curves[s.config])}"/>`).join("")}` : ""}<path class="main" stroke-dasharray="${dash[v]}" d="${path(mainOf(v))}"/></g>`;
  }).join("");
  for (const v of order.reverse().filter(q => sets[q].length > 1 && open(q))) { names += `<g class="vn ${lit(v) ? "lit" : ""}" data-line="${esc(v)}">`; for (const s of sets[v]) {   // an effort's name goes where its line is furthest from the variant's others
    const others = sets[v].filter(o => o !== s).map(o => curves[o.config]);
    let best = null;
    for (let x = P.left + 30; x < right - 40; x += 8) { const y = read(curves[s.config], T(x)), room = Math.min(...others.map(o => Math.abs(read(o, T(x)) - y))); if (y > .06 && (!best || room > best.room)) best = {x, y, room}; }
    if (best) names += label(best.x, Y(best.y), s.effort, `small${s.config === B.picks[v] ? " lit" : ""}`, [[4, 12, "start"], [-4, -6, "end"], [14, 14, "start"], [-14, -8, "end"], [26, 16, "start"]]);
  } names += "</g>"; }
  if (within) g += `<line class="limit" x1="${X(within)}" x2="${X(within)}" y1="${P.top}" y2="${base}"/>`;
  g += names + HOT + strip(X, right, base) + `<g class="cursor" visibility="hidden"><line y1="${P.top}" y2="${base}"/><rect x="-26" y="${base + 3}" width="52" height="17" rx="5"/><text y="${base + 15}" text-anchor="middle"></text></g>`;
  return `<svg class="mcurve" viewBox="0 0 ${W} ${H}" width="100%" tabindex="0" role="img" aria-label="Score over duration, by model variant. ${esc(vs.map(v => `${B.names[v]} ${pct1(main(v).score)}`).join(", "))}. Use the arrow keys to read it.">${g}</svg><p class="mcsay sr-only" aria-live="polite" aria-atomic="true"></p>`;
}

/** who is tied with the one that leads in this part, in words (of the main entries: the server judges those over the durations) */
function also(l) {
  if (selected.size) return "";
  const {B} = shown, there = B.sections.filter(s => (l.to == null || s.from < l.to) && (s.to == null || s.to > l.from));
  const names = Object.keys(B.picks).filter(v => B.picks[v] !== l.config && there.some(s => s.tied.includes(B.picks[v]))).map(v => B.names[v]);
  return names.length ? ` Tied with it for all or part of that: ${names.join(", ")}.` : "";
}
/** which setting is highest where, under the axis: of the main entries, or of all efforts of the selected variants */
function strip(X, right, base) {
  const {B, style, sets, vs, leads} = shown;
  return leads.map(l => {
    const v = vs.find(q => sets[q].some(s => s.config === l.config)), s = sets[v].find(q => q.config === l.config), x0 = X(l.from), x1 = l.to == null ? right : X(l.to), w = x1 - x0;
    const full = selected.size ? `${B.names[v]} ${s.effort}`.trim() : B.names[v], short = B.names[v].split("-").slice(0, 1)[0];
    const words = (selected.size ? selected.size > 1 ? [full, `${short} ${s.effort}`, s.effort] : [s.effort || full] : [full]).find(t => w > 6.2 * t.length + 4);
    return w < 1 ? "" : `<g class="lead ${selected.size && s.shade < .6 ? "pale" : ""}" data-cfg="${esc(l.config)}" style="${style[v]};${selected.size ? tint(s) : "--t:100%"}"><title>${esc(`${full} is highest from ${dur(l.from)}${l.to == null ? "" : ` to ${dur(l.to)}`}.${also(l)}`)}</title>
      <rect x="${x0 + .75}" y="${base + 23}" width="${Math.max(w - 1.5, 1)}" height="15" rx="2"/>${words ? `<text x="${x0 + w / 2}" y="${base + 34}" text-anchor="middle">${esc(words)}</text>` : ""}</g>`;
  }).join("");
}

/** read the chart at x: mark who is tied there and show the scores reached by then. The rows keep their place. */
function point(box, x) {
  const {B, vs, T, right, within, sure, curves, main} = shown, cur = box.querySelector(".cursor");
  hover = x == null ? null : Math.min(right, Math.max(P.left, x));
  const t = hover == null ? null : T(hover), sec = t == null ? null : B.sections.findLast(s => s.from <= t);
  const tied = t == null ? vs.filter(v => main(v).tied) : vs.filter(v => sec?.tied.includes(B.picks[v]));
  cur.setAttribute("visibility", t == null ? "hidden" : "visible");
  if (t != null) { cur.setAttribute("transform", `translate(${hover.toFixed(1)} 0)`); cur.querySelector("text").textContent = dur(t); }
  box.classList.toggle("reading", t != null && sure);
  if (!selected.size && sure) box.querySelectorAll("[data-line]").forEach(p => p.classList.toggle("lit", tied.includes(p.dataset.line)));
  box.querySelectorAll("li[data-v]").forEach(li => li.classList.toggle("tiednow", tied.includes(li.dataset.v)));
  box.querySelectorAll("[data-config]").forEach(n => { n.textContent = pct1(t == null ? B.rows[n.dataset.config].score : curves[n.dataset.config] ? read(curves[n.dataset.config], t) : null); });
  const h = box.querySelector("[data-say]");
  h.dataset.usual ??= h.textContent;
  h.textContent = t == null || !sure ? h.dataset.usual : `${tied.length > 1 ? "Marked: tied for best" : "Marked: best"} within ${dur(t)}`;
  box.querySelector(".mcsay").textContent = t == null ? "" : `Within ${dur(t)}: ${tied.map(v => B.names[v]).join(", ") || "too early to say"}`;
}

/** the setting whose drawn line is nearest to (x, y), or null; a step counts over its whole height */
const near = (x, y) => {
  const {vs, sets, curves, B, Y, T, right} = shown, at = v => T(Math.min(right, Math.max(P.left, v)));
  let best = null, d = 9;
  for (const v of vs) for (const s of sets[v]) {
    const main = s.config === B.picks[v];
    if (!main && !(open(v) && lit(v))) continue;
    const c = curves[s.config], low = Y(read(c, at(x - 3))), high = Y(read(c, at(x + 3))), off = y > low ? y - low : y < high ? high - y : 0;
    if (off < d) { d = off; best = {v, config: s.config}; }
  }
  return best;
};
/** highlight one setting: its line or dot, its row, and its name beside it. at: the x to put the name at */
const HOT = `<g class="hotone" visibility="hidden"><path/><text></text></g>`;
function highlight(box, config, x) {
  const {B, vs, sets, style, dash, curves} = shown, v = vs.find(q => sets[q].some(s => s.config === config)), s = v && sets[v].find(q => q.config === config);
  box.classList.toggle("hashot", !!s);
  box.querySelectorAll("[data-row],[data-cfg]").forEach(n => n.classList.toggle("hot", !!s && (n.dataset.row ?? n.dataset.cfg) === config));
  const g = box.querySelector(".hotone");
  if (!g) return;
  const dot = s && box.querySelector(`circle[data-cfg="${CSS.escape(config)}"]`), curve = box.querySelector(".mcurve");
  g.setAttribute("visibility", s && (curve || dot) ? "visible" : "hidden");
  if (!s || !(curve || dot)) return;
  g.setAttribute("style", `${style[v]};${tint(s)}`);
  const px = curve ? x ?? P.left + .45 * (shown.right - P.left) : +dot.getAttribute("cx"), py = curve ? shown.Y(read(curves[config], shown.T(px))) : +dot.getAttribute("cy");
  const line = g.querySelector("path"), text = g.querySelector("text"), name = `${B.names[v]} ${s.effort}`.trim(), left = px - 14 - 6.6 * name.length > P.left;
  line.setAttribute("d", curve ? shown.path(curves[config]) : "");
  line.setAttribute("stroke-dasharray", curve ? dash[v] : "");
  text.textContent = name;
  text.setAttribute("text-anchor", left ? "end" : "start");
  text.setAttribute("x", px + (left ? -12 : 12));
  text.setAttribute("y", py + (left ? -10 : 20));
}

/** onChange: the selection changed */
export function wireModelCurves(root, onChange) {
  changed = onChange;
  const at = (svg, e) => { const r = svg.getBoundingClientRect(), k = W / r.width; return [(e.clientX - r.left) * k, (e.clientY - r.top) * k]; };
  root.addEventListener("pointermove", e => { const svg = e.target.closest?.("svg.mcurve"); const box = e.target.closest?.(".mc");
    if (svg) { const [x, y] = at(svg, e), lead = e.target.closest(".lead"); point(box, x); highlight(box, lead ? lead.dataset.cfg : near(x, y)?.config, x); }
    else if (box) highlight(box, (e.target.closest("[data-row]") ?? e.target.closest("[data-cfg]"))?.dataset[e.target.closest("[data-row]") ? "row" : "cfg"]);
  });
  root.addEventListener("pointerout", e => { const box = e.target.closest?.(".mc"); if (box && !box.contains(e.relatedTarget)) highlight(box, null); });
  root.addEventListener("pointerout", e => { const svg = e.target.closest?.("svg.mcurve"); if (svg && !svg.contains(e.relatedTarget)) point(svg.closest(".mc"), null); });
  root.addEventListener("click", e => {
    const li = e.target.closest(".mc li[data-v] > button"), svg = e.target.closest("svg.mcurve"), mark = e.target.closest(".mmap [data-mark]");
    if (mark) selectVariant(mark.dataset.mark);
    else if (li) selectVariant(li.parentElement.dataset.v);
    else if (svg) { const v = near(...at(svg, e))?.v; v ? selectVariant(v) : clear(); }
    else if (e.target.closest(".mmap, [data-clear]")) clear();
  });
  // the keyboard on a row does what the pointer does
  root.addEventListener("focusin", e => { const row = e.target.closest?.(".mc li[data-v] > button")?.querySelector("[data-row]"); if (row) highlight(row.closest(".mc"), row.dataset.row); });
  root.addEventListener("focusout", e => { const li = e.target.closest?.(".mc li[data-v]"); if (li) highlight(li.closest(".mc"), null); });
  root.addEventListener("keydown", e => {
    const d = {ArrowRight: 10, ArrowLeft: -10}[e.key], svg = e.target.closest?.("svg.mcurve");
    if (d && svg) { e.preventDefault(); point(svg.closest(".mc"), hover == null ? P.left : hover + d); }
  });
}
export function restoreModelCurves(root) { const box = root.querySelector(".mc:has(.mcurve)"); if (box && hover != null) point(box, hover); }
