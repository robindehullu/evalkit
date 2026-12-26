/* What the Leaderboards tab has chosen, shared by the suite board and the combined board. */
import {XMETRIC_OPTION} from "./labels.js";

export const ALL = "__all";
export const state = {suite: ALL, xmetric: "duration", showArchived: false};

/** the control of the quality vs speed chart: its x axis */
export const xsel = () => `<span class="chartopts"><label class="sr-only" for="xsel">Quality against</label><select class="xsel" id="xsel">` +
  Object.entries(XMETRIC_OPTION).map(([k, l]) => `<option value="${k}" ${k === state.xmetric ? "selected" : ""}>${l}</option>`).join("") + "</select></span>";
