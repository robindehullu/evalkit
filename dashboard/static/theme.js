/* Dark by default; the choice is remembered in this browser. A plain script in the page's head, not a module, so it runs
   before the page paints and does not flash. main.js has the button. */
if (localStorage.getItem("evalkit-theme") === "light") document.documentElement.dataset.theme = "light";
