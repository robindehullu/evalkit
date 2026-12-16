/* How configs and suites are named on the pages. A config is shown as its model variant (its label); its name is in
   the tooltip. A suite is shown by its description; its name is in the tooltip. */
import {get} from "./api.js";
import {esc} from "./format.js";
import {WORD} from "./labels.js";

export const shared = {labels: {}, suites: []};

export async function loadShared() {
  [shared.labels, shared.suites] = await Promise.all([get("/api/labels"), get("/api/suites")]);
}

export const cfgLabel = c => shared.labels[c]?.label ?? c;
export const cfgStatus = c => shared.labels[c]?.status;
export const cfgHtml = c => `<span title="config ${esc(c)}">${esc(cfgLabel(c))}</span>` +
  (cfgStatus(c) === "archived" ? ` <span class="tag" title="${esc(WORD.archivedTip)}">${WORD.archived}</span>` : "");

/** a description cut to its first sentence or parenthesis, at most `max` characters: "core-skills block: 4 fake-premise questions (should not invent ...)" -> "core-skills block: 4 fake-premise questions" */
export function short(text, max = 72) {
  const first = text.split(/\. | \(/)[0];
  return first.length <= max ? first : first.slice(0, max).replace(/\s+\S*$/, "") + "…";
}
export const suiteName = slug => {
  const s = shared.suites.find(x => x.name === slug);
  return s?.description ? short(s.description) : slug;
};
export const suiteHtml = slug => `<span title="suite ${esc(slug)}">${esc(suiteName(slug))}</span>`;
export const suiteOf = slug => shared.suites.find(s => s.name === slug);
