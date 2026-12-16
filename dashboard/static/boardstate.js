/* What the Leaderboards tab has chosen, shared by the suite board and the combined board. */
import {XMETRIC_OPTION} from "./labels.js";

export const ALL = "__all";
export const state = {suite: ALL, xmetric: "time", showArchived: false};

export const xsel = () => `<label class="sr-only" for="xsel">Quality against</label><select class="xsel" id="xsel" style="float:right;margin-top:-4px">` +
  Object.entries(XMETRIC_OPTION).map(([k, l]) => `<option value="${k}" ${k === state.xmetric ? "selected" : ""}>${l}</option>`).join("") + "</select>";
