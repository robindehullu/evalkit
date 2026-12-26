/* The dashboard's entry point: tabs, polling, the day/night switch, the hardware bar (hardware.js). Each tab is one module that fills the section of
   index.html with its id; a failed request shows its status and message above the tab and leaves the rest as it was. */
import {loadShared} from "./names.js";
import {$, $$, clearError, showError} from "./dom.js";
import {decorate, icon} from "./icons.js";
import {initBoard, loadBoard, refreshBoard} from "./board.js";
import {initHardware} from "./hardware.js";
import {loadLive} from "./live.js";
import {initRuns, loadRuns} from "./runs_tab.js";
import {initStudies, loadStudies} from "./studies.js";
import {initParallel, loadParallel} from "./parallel.js";
import {initResults, loadResults} from "./results.js";
import {loadUsage} from "./usage.js";

/* tab -> how to load it and how often (ms) to refresh it while it is open; the board waits while a dropdown has focus */
const TABS = {
  live: {load: loadLive, every: 5000},
  runs: {load: loadRuns, every: 5000},
  results: {load: loadResults, every: 15000},
  board: {load: loadBoard, refresh: refreshBoard, every: 15000},
  studies: {load: loadStudies, every: 15000},
  parallel: {load: loadParallel, every: 5000},
  usage: {load: loadUsage, every: 60000},
};
const ALIAS = {queue: "runs"};   // old links
const fromHash = () => { const t = location.hash.slice(1).split(/[/?]/)[0]; return TABS[ALIAS[t] || t] ? ALIAS[t] || t : "live"; };
let tab = fromHash();

async function run(k, fn = TABS[k].load) {
  try {
    await fn();
    clearError(k);
    $("#stamp").textContent = "updated " + new Date().toLocaleTimeString("en-GB");
  } catch (e) {
    showError(k, e);
  }
}

function show() {
  $$("#tabs button").forEach(b => {
    const on = b.dataset.k === tab;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", on);
    b.tabIndex = on ? 0 : -1;
  });
  $$("main section").forEach(s => s.classList.toggle("on", s.id === tab));
  loadShared().then(() => run(tab), e => showError(tab, e));
}

$("#tabs").addEventListener("click", e => {
  const b = e.target.closest("button[data-k]");
  if (b) { tab = b.dataset.k; location.hash = tab; show(); }
});
$("#tabs").addEventListener("keydown", e => {   // arrow keys move between tabs
  const ks = Object.keys(TABS), i = ks.indexOf(tab), d = {ArrowRight: 1, ArrowLeft: -1}[e.key];
  if (d) { tab = ks[(i + d + ks.length) % ks.length]; location.hash = tab; show(); $(`#tabs [data-k="${tab}"]`).focus(); }
});
window.addEventListener("hashchange", () => {   // #parallel/<id> and #results/<suite>/<task> name a place within their tab
  const t = fromHash();
  if (t !== tab || t === "parallel" || t === "results") { tab = t; show(); }
});
for (const [k, t] of Object.entries(TABS)) {
  setInterval(() => { if (tab === k && !document.hidden) run(k, t.refresh || t.load); }, t.every);
}

/* ---- day / night ---- */
const theme = $("#theme");
const paintTheme = () => {
  const light = document.documentElement.dataset.theme === "light";
  theme.innerHTML = icon(light ? "moon" : "sun");
  theme.title = light ? "Switch to dark" : "Switch to light";
  theme.setAttribute("aria-label", theme.title);
};
theme.onclick = () => {
  const r = document.documentElement, light = r.dataset.theme !== "light";
  r.classList.add("themefade");
  if (light) r.dataset.theme = "light"; else delete r.dataset.theme;
  localStorage.setItem("evalkit-theme", light ? "light" : "dark");
  paintTheme();
  setTimeout(() => r.classList.remove("themefade"), 350);
};

decorate();
paintTheme();
initHardware();
initRuns();
initBoard();
initStudies();
initParallel();
initResults(() => run("results"));
show();
