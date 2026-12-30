/* A model variant in a leaderboard table: lead (rank, fold button or tick box) and name on one line, its labels (text
   with an icon) on their own line under the name. What a config cannot take (evalkit/support.py) is shown as an icon
   after its name, on every page, and as n/a in the cells, never as a score. A config that answers without thinking has
   an icon there too; it takes every task, so no cell changes. */
import {heat} from "./charts.js";
import {esc, groupBy, pct} from "./format.js";
import {WORD} from "./labels.js";
import {cfgLabel, cfgMissing, cfgStatus, cfgThinks, suiteName} from "./names.js";

const IC = {
  archived: '<rect x="2" y="3" width="12" height="3" rx="1"/><path d="M3 6v7h10V6M6.5 9h3"/>',
  imported: '<path d="M8 2v8M5 7l3 3 3-3M2.5 11v2.5h11V11"/>',
  vision: '<path d="M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/><path d="M2.5 13.5l11-11"/>',
  long_context: '<path d="M2 4h12M2 7h12M2 10h7"/><path d="M2.5 14.5l11-11"/>',
  no_thinking: '<path d="M4.3 10.5a2.8 2.8 0 0 1-.3-5.5 4 4 0 0 1 7.8-.4 3 3 0 0 1-.1 5.9z"/><path d="M12 13h.01M14.4 14.8h.01M2.5 13.5l11-11"/>',
  language: '<path d="M2 3h12v8H7.5L4.5 13.5V11H2z"/><path d="M2.5 14.5l11-13"/>',
  outdated: '<circle cx="8" cy="8" r="6"/><path d="M8 4.5V8l2.5 1.5"/>',
  incomplete: '<circle cx="8" cy="8" r="6"/><path d="M8 5v3.5M8 11h.01"/>',
  builds: '<rect x="2" y="2.5" width="12" height="4" rx="1"/><rect x="2" y="9.5" width="12" height="4" rx="1"/>',
};
const tag = (kind, text, tip) => `<span class="ic" title="${esc(tip)}"><svg viewBox="0 0 16 16" aria-hidden="true">${IC[kind]}</svg>${esc(text)}</span>`;
const mark = (kind, text, tip) => `<span class="ic" role="img" aria-label="${esc(text)}" title="${esc(tip)}"><svg viewBox="0 0 16 16" aria-hidden="true">${IC[kind]}</svg></span>`;

/** a capability without an icon of its own yet */
IC.other = '<circle cx="8" cy="8" r="6"/><path d="M3.8 12.2l8.4-8.4"/>';
/** the words for a missing capability; one that is not here (language) is named by its reason */
const NOSUP = {vision: "no vision", long_context: "no long context"};
/** what cannot be taken ({kind: why}), as icons alone: the tooltip has the words */
const supIcons = missing => Object.entries(missing || {}).map(([k, why]) => " " + mark(IC[k] ? k : "other", NOSUP[k] ?? why, WORD.naTip(why))).join("");
const thinkIcon = thinks => thinks ? "" : " " + mark("no_thinking", WORD.noThinking, WORD.noThinkingTip);
/** the icons after a config's name; they tell apart two model variants with the same name */
export const cfgIcons = c => supIcons(cfgMissing(c)) + thinkIcon(cfgThinks(c));
/** the icons after the name of a model variant, where a row is a variant and not a config */
export const variantIcons = v => (v.vision ? "" : supIcons({vision: NOSUP.vision})) + thinkIcon(v.thinking);
/** a config's name as the pages show it, with its icons */
export const cfgHtml = c => `<span title="config ${esc(c)}">${esc(cfgLabel(c))}</span>${cfgIcons(c)}` +
  (cfgStatus(c) === "archived" ? ` <span class="tag" title="${esc(WORD.archivedTip)}">${WORD.archived}</span>` : "");
export const archTag = () => " " + tag("archived", WORD.archived, WORD.archivedTip);
export const retTag = () => " " + tag("archived", WORD.retired, WORD.retiredTip);
export const impTag = (imported, n) => imported ? " " + tag("imported", WORD.imported, WORD.importedTip())
  : n ? " " + tag("imported", `${n} ${WORD.imported}`, WORD.importedTip(n)) : "";
/** counted answers made with an older config version or answer format (the leaderboard view's out_of_date) */
export const oodTag = n => n ? " " + tag("outdated", WORD.outdatedCount(n), WORD.outdatedCountTip(n)) : "";
/** answers from more than one build of the engine (a build accepted as the same: the leaderboard view's builds) */
export const buildsTag = n => n > 1 ? " " + tag("builds", WORD.builds(n), WORD.buildsTip(n)) : "";
/** a config's score bar: the icons beside the name (what it cannot take, and the state of its score) and, when it is out
    of date or incomplete, why its bar is pale */
export function barState(config, {outdated = 0, incomplete = false}) {
  const icons = cfgIcons(config) + (outdated ? " " + mark("outdated", WORD.outdated, WORD.outdatedCountTip(outdated)) : "")
    + (incomplete ? " " + mark("incomplete", WORD.incomplete, WORD.incompleteTip) : "");
  const why = [outdated && WORD.outdatedCount(outdated), incomplete && WORD.incomplete].filter(Boolean);
  return {icons, pale: why.length ? WORD.pale(why) : null};
}
/** the gaps of a model (the combined board's gaps) on one line: suites that miss the same are named together. who: the
    variant (markup), when others share its row. matters(gap): it affects the comparison shown, else the text stays grey */
export function gapLine(who, gaps, matters) {
  const waits = u => u ? u.judge + u.rejudge + u.grader : 0;
  const what = g => [g.graded < g.askable && WORD.gradedOf(g.graded, g.askable), waits(g.unscored) && WORD.toGrade(waits(g.unscored))].filter(Boolean).join(", ");
  const parts = groupBy(gaps, g => `${matters(g)}|${what(g)}`).map(([, gs]) => `<span class="${matters(gs[0]) ? "on" : ""}">${gs.map(g =>
    `<span title="${esc([suiteName(g.suite), g.unscored && WORD.unscoredTip(g.unscored)].filter(Boolean).join(". "))}">${esc(g.suite)}</span>`).join(", ")}: <b>${what(gs[0])}</b></span>`);
  return `<div class="gapline">${who ? who + " · " : ""}${parts.join("; ")}</div>`;
}

/** config: whose icons follow the name; href: where the name links to (the Results tab), if anywhere */
export const modelCell = (lead, config, name, labels, href = null) =>
  `<div class="mdl"><label><span>${lead}</span><span title="config ${esc(config)}">${href ? `<a class="plain" href="${esc(href)}">${esc(name)}</a>` : esc(name)}${cfgIcons(config)}</span></label><div class="labs">${labels.trim()}</div></div>`;
/** a model's cells for the category groups (evalkit/catalog.py): a group of several categories has the score of each in
    its tooltip. scores, na: by group; categories: by category */
export const groupCells = (groups, scores = {}, na = {}, categories = {}) => groups.map(g => {
  if (scores[g.name] == null && na[g.name]) return naCell(na[g.name]);
  const parts = g.categories.length > 1 ? g.categories.map(k => `${k} ${pct(categories[k])}`).join(" · ") : "";
  return `<td style="background:${heat(scores[g.name])}" title="${esc(parts)}">${pct(scores[g.name])}</td>`;
}).join("");
export const naCell = why => `<td class="na" title="${esc(WORD.naTip(why))}">${WORD.na}</td>`;
