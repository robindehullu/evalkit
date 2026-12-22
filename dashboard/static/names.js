/* How configs and suites are named on the pages. A config is shown as its model variant (its label); its name is in
   the tooltip. A suite is shown by its description, with its name in the tooltip; the chips of
   the combined board are the other way round. Suites and models that share the start of their name are a family. */
import {get} from "./api.js";
import {esc} from "./format.js";
import {WORD} from "./labels.js";

export const shared = {labels: {}, suites: []};

export async function loadShared() {
  [shared.labels, shared.suites] = await Promise.all([get("/api/labels"), get("/api/suites")]);
}

export const cfgLabel = c => shared.labels[c]?.label ?? c;
export const cfgStatus = c => shared.labels[c]?.status;
export const cfgModel = c => shared.labels[c]?.model;
export const cfgHtml = c => `<span title="config ${esc(c)}">${esc(cfgLabel(c))}</span>` +
  (cfgStatus(c) === "archived" ? ` <span class="tag" title="${esc(WORD.archivedTip)}">${WORD.archived}</span>` : "");

/** a description cut to its first sentence or parenthesis, at most `max` characters: "Short Python functions (8, checked by tests)" -> "Short Python functions" */
export function short(text, max = 72) {
  const first = text.split(/\. | \(/)[0];
  return first.length <= max ? first : first.slice(0, max).replace(/\s+\S*$/, "") + "…";
}
export const suiteName = slug => {
  const s = shared.suites.find(x => x.name === slug);
  return s?.description ? short(s.description) : slug;
};
export const suiteHtml = slug => `<span title="suite ${esc(slug)}">${esc(suiteName(slug))}</span>`;
/** the dash-separated start that all suites of a suite's collection share ("short" of short-math), "" when there is none.
    The smallest collection that holds it decides */
export function suiteFamily(slug) {
  const own = shared.suites.filter(s => s.collection?.includes(slug)).sort((a, b) => a.collection.length - b.collection.length)[0];
  if (!own) return "";
  const parts = own.collection.map(s => s.split("-")), n = parts[0].findIndex((p, i) => parts.some(q => q[i] !== p));
  return parts[0].slice(0, Math.max(n, 0)).join("-");
}
/** the part of a model variant's name that is its model ("Qwen4-35B-A3B" of "Qwen4-35B-A3B Q4_K_M"), else all of it */
export const modelFamily = (config, name) => name.toLowerCase().startsWith((cfgModel(config) ?? name) + " ") ? name.slice(0, cfgModel(config).length) : name;
export const suiteOf = slug => shared.suites.find(s => s.name === slug);
