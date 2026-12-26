/* What the Leaderboards tab has chosen, shared by the suite board and the combined board. */
import {esc} from "./format.js";
import {WORD, XMETRIC_OPTION} from "./labels.js";

export const ALL = "__all";
export const state = {suite: ALL, xmetric: "duration", showArchived: false, asked: null};   // asked: the capabilities switched on (null: the server's defaults)

/** the control of the quality vs speed chart: its x axis */
export const xsel = () => `<span class="chartopts"><label class="sr-only" for="xsel">Quality against</label><select class="xsel" id="xsel">` +
  Object.entries(XMETRIC_OPTION).map(([k, l]) => `<option value="${k}" ${k === state.xmetric ? "selected" : ""}>${l}</option>`).join("") + "</select></span>";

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
