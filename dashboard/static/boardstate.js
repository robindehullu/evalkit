/* What the Leaderboards tab has chosen, shared by the suite board and the combined board. */
import {esc} from "./format.js";
import {dur} from "./format.js";
import {COLUMN, WORD, XMETRIC_OPTION} from "./labels.js";

export const ALL = "__all";
export const state = {suite: ALL, xmetric: "curve", within: null, showArchived: false, asked: null, tasks: null};   // asked: the capabilities switched on (null: the server's defaults); within: the limit in seconds (null: none); tasks: only the short, medium or long ones (null: all)

/** seconds of a duration as people write it (format.js, dur): 90s, 5m, 1m 30s, 1.5h; a bare number is minutes. null: no
    limit (empty); undefined: not a duration */
export function seconds(text) {
  const t = text.trim().toLowerCase(), unit = {s: 1, m: 60, h: 3600};
  if (!t) return null;
  if (/^\d*\.?\d+$/.test(t)) return +t > 0 ? +t * 60 : undefined;
  if (!/^(\d*\.?\d+\s*(s|m|h|sec|min)\s*)+$/.test(t)) return undefined;
  const sum = [...t.matchAll(/(\d*\.?\d+)\s*([smh])/g)].reduce((a, m) => a + m[1] * unit[m[2]], 0);
  return sum > 0 ? sum : undefined;
}

/** the column of the score within the limit, when one is set. value: a table row's score */
export const withinColumn = value => state.within ? [{key: "score_within", label: `${COLUMN.score_within[0]} ${dur(state.within)}`, tip: COLUMN.score_within[1], num: true, value}] : [];

/** the controls of the quality vs speed card: the limit and the chart's x axis. settings: this board has the dot per setting */
export const xsel = (settings = false) => `<span class="chartopts"><label for="within" title="${esc(COLUMN.score_within[1])}">within</label><input id="within" type="text" size="8" autocomplete="off" placeholder="no limit" title="For example 90s, 5m or 1h. Empty: no limit." value="${state.within ? dur(state.within) : ""}"><label class="sr-only" for="xsel">Quality against</label><select class="xsel" id="xsel">` +
  Object.entries(XMETRIC_OPTION).filter(([k]) => settings || k !== "settings").map(([k, l]) => `<option value="${k}" ${k === state.xmetric ? "selected" : ""}>${l}</option>`).join("") + "</select></span>";

/** the capabilities to compare on (evalkit/support.py, CAPABILITIES), as chips to switch: filled = its questions count and
    models without it are left out, dashed = its questions are dropped. d: a board as the server sent it */
export const capSwitches = d => d.capabilities.length ? `<span class="caps" role="group" aria-label="Compare on"><span class="muted">Compare on</span>${d.capabilities.map(c =>
  `<label class="chip" title="${esc(WORD.capTip(c))}"><input class="sr-only" type="checkbox" data-cap="${esc(c.name)}" ${c.on ? "checked" : ""} ${c.fixed ? "disabled" : ""}>${esc(c.label)}</label>`).join("")}</span>` : "";

/** the person switched capability `name`; asked: the board's `asked` (it holds the ones this board does not offer too) */
export function switchCap(asked, name, on) {
  const next = new Set(state.asked ?? asked);   // the last click counts, also before its board has arrived
  on ? next.add(name) : next.delete(name);
  state.asked = [...next];
}
