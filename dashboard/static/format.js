/* Number, time and text formatting: the one place that decides how the pages write values.
   Dates are always `2026-12-15 14:32` (local time, 24 h); sizes are GiB; durations are s, m or h. */
export const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));

export const fmt = (x, d = 0) => x == null || isNaN(x) ? "–"
  : Number(x).toLocaleString("en-GB", {maximumFractionDigits: d, minimumFractionDigits: d});
export const pct = x => x == null ? "–" : fmt(100 * x, 0) + "%";
/** a duration: 0.4s, 25s, 1m 30s (to the second up to 10 minutes), 25m, 1.5h */
export const dur = s => {
  if (s == null) return "–";
  const r = Math.round(s), rest = r % 60;
  return s > 0 && s < .95 ? fmt(s, 1) + "s" : r < 60 ? r + "s" : r < 600 ? `${Math.floor(r / 60)}m${rest ? ` ${rest}s` : ""}`
    : Math.round(s / 60) < 60 ? fmt(s / 60) + "m" : fmt(s / 3600, 1) + "h";
};

const two = n => String(n).padStart(2, "0");
const date = d => `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
const clockOf = d => `${two(d.getHours())}:${two(d.getMinutes())}`;
/** a moment (seconds since the epoch) as 2026-12-15 14:32 */
export const dt = t => t ? (d => `${date(d)} ${clockOf(d)}`)(new Date(t * 1000)) : "–";
/** hours and minutes of a moment, for chart axes: 14:32 */
export const clock = t => clockOf(new Date(t * 1000));
/** month-day and time of a moment, for chart axes over days: 12-15 14:32 */
export const shortDt = t => (d => `${two(d.getMonth() + 1)}-${two(d.getDate())} ${clockOf(d)}`)(new Date(t * 1000));
/** a chart axis label for a day: 2026-12-15 -> 12-15 */
export const dayShort = d => d.slice(5);
/** seconds since a moment */
export const since = t => Date.now() / 1000 - t;
export const ago = t => {
  if (!t) return "–";
  const s = since(t);
  return s < 90 ? fmt(s) + "s ago" : s < 5400 ? fmt(s / 60) + "m ago" : s < 172800 ? fmt(s / 3600, 1) + "h ago" : fmt(s / 86400) + "d ago";
};
/** the items in groups, [[key, items]], in the order the keys first appear */
export const groupBy = (xs, key) => [...xs.reduce((m, x) => m.set(key(x), [...(m.get(key(x)) || []), x]), new Map())];
export const plural = (n, word) => `${fmt(n)} ${word}${n === 1 ? "" : "s"}`;
