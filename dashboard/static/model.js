/* A model variant in a leaderboard table: lead (rank, fold button or tick box) and name on one line, its labels (text
   with an icon) on their own line under the name. What a config cannot take (evalkit/support.py) is shown as a tag at
   its name and as n/a in the cells, never as a score. */
import {esc} from "./format.js";
import {WORD} from "./labels.js";

const IC = {
  archived: '<rect x="2" y="3" width="12" height="3" rx="1"/><path d="M3 6v7h10V6M6.5 9h3"/>',
  imported: '<path d="M8 2v8M5 7l3 3 3-3M2.5 11v2.5h11V11"/>',
  vision: '<path d="M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/><path d="M2.5 13.5l11-11"/>',
  long_context: '<path d="M2 4h12M2 7h12M2 10h7"/><path d="M2.5 14.5l11-11"/>',
  outdated: '<circle cx="8" cy="8" r="6"/><path d="M8 4.5V8l2.5 1.5"/>',
  incomplete: '<circle cx="8" cy="8" r="6"/><path d="M8 5v3.5M8 11h.01"/>',
  builds: '<rect x="2" y="2.5" width="12" height="4" rx="1"/><rect x="2" y="9.5" width="12" height="4" rx="1"/>',
};
const tag = (kind, text, tip) => `<span class="ic" title="${esc(tip)}"><svg viewBox="0 0 16 16" aria-hidden="true">${IC[kind]}</svg>${esc(text)}</span>`;

const NOSUP = {vision: "no vision", long_context: "no long context"};
export const supTags = missing => Object.entries(missing || {}).map(([k, why]) =>
  " " + tag(IC[k] ? k : "vision", NOSUP[k] || k, `${NOSUP[k] || k} (${why}): ${WORD.naTip(why)}`)).join("");
export const archTag = () => " " + tag("archived", WORD.archived, WORD.archivedTip);
export const retTag = () => " " + tag("archived", WORD.retired, WORD.retiredTip);
export const impTag = (imported, n) => imported ? " " + tag("imported", WORD.imported, WORD.importedTip())
  : n ? " " + tag("imported", `${n} ${WORD.imported}`, WORD.importedTip(n)) : "";
/** counted answers made with an older config version or answer format (the leaderboard view's out_of_date) */
export const oodTag = n => n ? " " + tag("outdated", WORD.outdatedCount(n), WORD.outdatedCountTip(n)) : "";
/** answers from more than one build of the engine (a build accepted as the same: the leaderboard view's builds) */
export const buildsTag = n => n > 1 ? " " + tag("builds", WORD.builds(n), WORD.buildsTip(n)) : "";
export const incTag = () => " " + tag("incomplete", WORD.incomplete, WORD.incompleteTip);

export const modelCell = (lead, config, name, labels) =>
  `<div class="mdl"><label>${lead}<span title="config ${esc(config)}">${esc(name)}</span></label><div class="labs">${labels.trim()}</div></div>`;
export const naCell = why => `<td class="na" title="${esc(WORD.naTip(why))}">${WORD.na}</td>`;

/** the † mark and its footnote for scores that leave some tasks out because the model cannot take them */
export const DAG = "† ";
export const dagNote = list => list.length ? `<div class="tag" style="margin-top:8px">† scored without the tasks it cannot take: ${list.map(esc).join("; ")}</div>` : "";
