/* Small DOM helpers shared by the pages. Pages build HTML strings with esc() on every value they did not write. */
import {ApiError} from "./api.js";
import {icon} from "./icons.js";
import {STATE} from "./labels.js";

export const $ = s => document.querySelector(s);
export const $$ = s => [...document.querySelectorAll(s)];
export const card = (title, body, style = "", cls = "") => `<div class="card ${cls}" style="${style}"><h3>${title}</h3>${body}</div>`;
export const kpi = (title, value, sub = "") => `<div class="card kpi"><h3>${title}</h3><div class="v">${value}</div><div class="s">${sub}</div></div>`;
export const errorHtml = e => `<p class="err" role="alert">${e.status ? `Error ${e.status}: ` : ""}${e.message.replace(/</g, "&lt;")}</p>`;

/** a state as a pill with an icon, always with its text */
export function statePill(state) {
  const [text, ic, cls, tip] = STATE[state] ?? [state, "clock", "waiting", ""];
  return `<span class="pill ${cls}" title="${tip}">${icon(ic, ic === "loader-circle" ? "spin" : "")}${text}</span>`;
}

export function toast(text) {
  const e = document.createElement("div");
  e.className = "toast";
  e.setAttribute("role", "status");
  e.textContent = text;
  document.body.appendChild(e);
  setTimeout(() => e.remove(), 3200);
}

/** run render() and keep the scroll position of the elements matching selector (a redraw would reset them) */
export function keepScroll(root, selector, render) {
  const at = [...root.querySelectorAll(selector)].map(e => [e.scrollLeft, e.scrollTop]);
  render();
  root.querySelectorAll(selector).forEach((e, i) => { if (at[i]) [e.scrollLeft, e.scrollTop] = at[i]; });
}

/** show an API error above the page of `tab` (#<tab>-error); anything that is not an ApiError is a bug and is thrown on */
export function showError(tab, e) {
  if (!(e instanceof ApiError)) throw e;
  $("#" + tab + "-error").innerHTML = errorHtml(e);
}
export const clearError = tab => { $("#" + tab + "-error").innerHTML = ""; };
