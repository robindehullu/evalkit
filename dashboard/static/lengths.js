/* Short, medium and long tasks on the shared tasks board (evalkit/task_length.py): the switch that puts the board on one group,
   and the table with a column per group. The groups are the same whatever is compared. evalkit/margin.py says which entry is marked;
   this file draws. */
import {dur, esc, fmt, plural} from "./format.js";
import {WORD} from "./labels.js";
import {settingsOf, tint, variantColour} from "./modelcurves.js";
import {cfgIcons} from "./model.js";

const holds = g => Object.entries(g.categories).map(([k, n]) => `${esc(k.replaceAll("_", " "))} ${n}`).join(", ");

/** the switch, and in words what is shown. b: the board */
export function lengthSwitch(b) {
  const g = b.lengths.find(x => x.name === b.tasks), option = (key, text, n) => `<button type="button" data-tasks="${key}" class="${(b.tasks ?? "") === key ? "on" : ""}" aria-pressed="${(b.tasks ?? "") === key}" ${n ? "" : "disabled"}>${text}</button>`;
  const says = !g ? `All ${plural(b.common, "shared task")}; every category weighs the same.`
    : g.n ? `${WORD.lengthOf[g.name](plural(g.n, "task"))}, typically ${dur(g.from)} to ${dur(g.to)}: ${holds(g)}. Every task weighs the same.` : "No shared task is in this group.";
  return `<div class="lengths"><span class="muted" id="lengths">Tasks</span><div class="seg" role="group" aria-labelledby="lengths">${option("", "all", 1)}${b.lengths.map(x => option(x.name, x.name, x.n || x === g)).join("")}</div><span class="muted says" title="${esc(WORD.lengthTip)}">${says}</span></div>`;
}

/** a row per variant, the highest score on the longest tasks first (so the group shown on the board changes nothing here), each cell its main entry on that group; once variants are selected, a row per effort of those. The rows
    are the ones the server compared (leads_of), so a mark never belongs to other rows than those shown. within: the limit, or null */
export function lengthTable(b, within) {
  const B = b.by_variant, L = b.lengths.filter(g => g.n), open = new Set(B.leads_of);
  if (!L.length) return "";
  const last = v => L.at(-1).rows[L.at(-1).picks[v.id]]?.score ?? -1, vs = [...B.variants].sort((x, y) => last(y) - last(x)), sets = Object.fromEntries(vs.map(v => [v.id, settingsOf(b, v)]));
  const rows = open.size ? vs.flatMap(v => sets[v.id].filter(s => open.has(s.config)).map((s, i) => ({v, s, first: !i, at: () => s.config}))) : vs.map(v => ({v, first: true, at: g => g.picks[v.id]}));
  const chip = (v, s) => s?.effort ? `<span class="eff">${sets[v.id].length > 1 ? `<i class="echip" style="${tint(s)}"></i>` : ""}${esc(s.effort)}</span>` : "";
  const cell = ({v, at}, g) => {
    const c = at(g), r = g.rows[c];
    if (!r) return "<td>–</td>";
    const top = r.behind === 0, mark = c === g.mark, gap = r.behind == null ? "" : fmt(100 * r.behind, 1);
    const note = mark ? (top ? WORD.useTop : WORD.use(gap)) : top ? WORD.highest : r.tied == null ? "" : `${gap} below`;
    const tip = top ? "The highest score of these rows." : r.behind == null ? WORD.noVerdictTip : `${fmt(100 * r.behind, 2)} points below the highest${r.margin == null ? "" : `, margin about ±${fmt(100 * r.margin, 1)}: ${r.tied ? "tied" : "behind"}`}.`;
    return `<td class="${mark ? "use" : r.tied === false ? "away" : ""}" title="${esc(`config ${c}. ${tip}`)}"><b>${fmt(100 * r.score, 1)}%</b> <span class="muted">${dur(r.duration)}</span> ${open.size ? "" : chip(v, sets[v.id].find(s => s.config === c))}${note ? `<small>${note}</small>` : ""}</td>`;
  };
  const head = ({v, s, first}) => `${first ? `<b>${esc(v.name)}</b>${cfgIcons(s?.config ?? v.main)}` : ""}${s ? ` ${chip(v, s)}` : ""}`;
  return `<div class="hs"><table class="bylength"><tr><th scope="col">model variant</th>${L.map(g => `<th scope="col">${g.name} tasks<small>${plural(g.n, "task")}, ${dur(g.from)} to ${dur(g.to)}<br>${holds(g)}</small></th>`).join("")}</tr>
    ${rows.map(r => `<tr class="${r.first ? "first" : ""}" style="${variantColour(b, r.v)}"><td>${head(r)}</td>${L.map(g => cell(r, g)).join("")}</tr>`).join("")}</table></div>
    <p class="rule">${WORD.lengthRule(open.size)}${L.some(g => g.mark) ? "" : ` ${WORD.noMarginTip}`}${within ? ` ${WORD.lengthNoLimit}` : ""}</p>`;
}
