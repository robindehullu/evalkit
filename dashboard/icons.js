/* evalkit dashboard icons: a subset of Lucide (https://lucide.dev, ISC licence, (c) Lucide Icons and Contributors),
   copied in so the dashboard needs no internet. To add one: copy the inner markup of icons/<name>.svg from
   github.com/lucide-icons/lucide into ICONS. Loaded before queue.js; icon(name) returns an inline SVG string.
   Also decorates the parts index.html draws (tabs, theme button, Live card titles) without changing index.html. */
const ICONS={
"activity": "<path d=\"M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2\"/>",
"arrow-down": "<path d=\"M12 5v14\"/><path d=\"m19 12-7 7-7-7\"/>",
"arrow-up": "<path d=\"m5 12 7-7 7 7\"/><path d=\"M12 19V5\"/>",
"chart-column": "<path d=\"M3 3v16a2 2 0 0 0 2 2h16\"/><path d=\"M18 17V9\"/><path d=\"M13 17V5\"/><path d=\"M8 17v-3\"/>",
"circle-check": "<circle cx=\"12\" cy=\"12\" r=\"10\"/><path d=\"m16 9-5.5 5.5L8 12\"/>",
"circle-exclamation-point": "<circle cx=\"12\" cy=\"12\" r=\"10\"/><line x1=\"12\" x2=\"12\" y1=\"8\" y2=\"12\"/><line x1=\"12\" x2=\"12.01\" y1=\"16\" y2=\"16\"/>",
"circle-x": "<circle cx=\"12\" cy=\"12\" r=\"10\"/><path d=\"m15 9-6 6\"/><path d=\"m9 9 6 6\"/>",
"clock": "<circle cx=\"12\" cy=\"12\" r=\"10\"/><path d=\"M12 6v6l4 2\"/>",
"cpu": "<path d=\"M12 20v2\"/><path d=\"M12 2v2\"/><path d=\"M17 20v2\"/><path d=\"M17 2v2\"/><path d=\"M2 12h2\"/><path d=\"M2 17h2\"/><path d=\"M2 7h2\"/><path d=\"M20 12h2\"/><path d=\"M20 17h2\"/><path d=\"M20 7h2\"/><path d=\"M7 20v2\"/><path d=\"M7 2v2\"/><rect x=\"4\" y=\"4\" width=\"16\" height=\"16\" rx=\"2\"/><rect x=\"8\" y=\"8\" width=\"8\" height=\"8\" rx=\"1\"/>",
"gauge": "<path d=\"m12 14 4-4\"/><path d=\"M3.34 19a10 10 0 1 1 17.32 0\"/>",
"hard-drive": "<path d=\"M10 16h.01\"/><path d=\"M2.212 11.577a2 2 0 0 0-.212.896V18a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-5.527a2 2 0 0 0-.212-.896L18.55 5.11A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z\"/><path d=\"M21.946 12.013H2.054\"/><path d=\"M6 16h.01\"/>",
"list-ordered": "<path d=\"M11 5h10\"/><path d=\"M11 12h10\"/><path d=\"M11 19h10\"/><path d=\"M4 4h1v5\"/><path d=\"M4 9h2\"/><path d=\"M6.5 20H3.4c0-1 2.6-1.925 2.6-3.5a1.5 1.5 0 0 0-2.6-1.02\"/>",
"list-plus": "<path d=\"M16 5H3\"/><path d=\"M11 12H3\"/><path d=\"M16 19H3\"/><path d=\"M18 9v6\"/><path d=\"M21 12h-6\"/>",
"loader-circle": "<path d=\"M21 12a9 9 0 1 1-6.219-8.56\"/>",
"memory-stick": "<path d=\"M12 12v-2\"/><path d=\"M12 18v-2\"/><path d=\"M16 12v-2\"/><path d=\"M16 18v-2\"/><path d=\"M2 11h1.5\"/><path d=\"M20 18v-2\"/><path d=\"M20.5 11H22\"/><path d=\"M4 18v-2\"/><path d=\"M8 12v-2\"/><path d=\"M8 18v-2\"/><rect x=\"2\" y=\"6\" width=\"20\" height=\"10\" rx=\"2\"/>",
"microchip": "<path d=\"M10 12h4\"/><path d=\"M10 17h4\"/><path d=\"M10 7h4\"/><path d=\"M18 12h2\"/><path d=\"M18 18h2\"/><path d=\"M18 6h2\"/><path d=\"M4 12h2\"/><path d=\"M4 18h2\"/><path d=\"M4 6h2\"/><rect x=\"6\" y=\"2\" width=\"12\" height=\"20\" rx=\"2\"/>",
"moon": "<path d=\"M20.985 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401\"/>",
"pause": "<rect x=\"14\" y=\"3\" width=\"5\" height=\"18\" rx=\"1\"/><rect x=\"5\" y=\"3\" width=\"5\" height=\"18\" rx=\"1\"/>",
"play": "<path d=\"M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z\"/>",
"plus": "<path d=\"M5 12h14\"/><path d=\"M12 5v14\"/>",
"rotate-ccw-clock": "<path d=\"M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8\"/><path d=\"M3 3v5h5\"/><path d=\"M12 7v5l4 2\"/>",
"rotate-ccw": "<path d=\"M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8\"/><path d=\"M3 3v5h5\"/>",
"server": "<rect width=\"20\" height=\"8\" x=\"2\" y=\"2\" rx=\"2\" ry=\"2\"/><rect width=\"20\" height=\"8\" x=\"2\" y=\"14\" rx=\"2\" ry=\"2\"/><line x1=\"6\" x2=\"6.01\" y1=\"6\" y2=\"6\"/><line x1=\"6\" x2=\"6.01\" y1=\"18\" y2=\"18\"/>",
"square": "<rect width=\"18\" height=\"18\" x=\"3\" y=\"3\" rx=\"2\"/>",
"sun": "<circle cx=\"12\" cy=\"12\" r=\"4\"/><path d=\"M12 2v2\"/><path d=\"M12 20v2\"/><path d=\"m4.93 4.93 1.41 1.41\"/><path d=\"m17.66 17.66 1.41 1.41\"/><path d=\"M2 12h2\"/><path d=\"M20 12h2\"/><path d=\"m6.34 17.66-1.41 1.41\"/><path d=\"m19.07 4.93-1.41 1.41\"/>",
"terminal": "<path d=\"M12 19h8\"/><path d=\"m4 17 6-6-6-6\"/>",
"thermometer": "<path d=\"M14 4v10.54a4 4 0 1 1-4 0V4a2 2 0 0 1 4 0\"/>",
"trash": "<path d=\"M10 11v6\"/><path d=\"M14 11v6\"/><path d=\"M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6\"/><path d=\"M3 6h18\"/><path d=\"M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2\"/>",
"trophy": "<path d=\"M10 14.66V17a1 1 0 0 1-1 1 2 2 0 0 0-2 2v2\"/><path d=\"M14 14.66V17a1 1 0 0 0 1 1 2 2 0 0 1 2 2v2\"/><path d=\"M17.916 10H19.5A2.5 2.5 0 0 0 22 7.5V5a1 1 0 0 0-1-1h-3\"/><path d=\"M4 22h16\"/><path d=\"M6 9a6 6 0 0 0 12 0V3a1 1 0 0 0-1-1H7a1 1 0 0 0-1 1z\"/><path d=\"M6.084 10H4.5A2.5 2.5 0 0 1 2 7.5V5a1 1 0 0 1 1-1h3\"/>",
"x": "<path d=\"M18 6 6 18\"/><path d=\"m6 6 12 12\"/>",
"zap": "<path d=\"M15.914 4a1.5 1.5 0 0 0-2.474-1.561l-9 9A1.5 1.5 0 0 0 5.5 14h4.002a.5.5 0 0 1 .471.666L8.086 20a1.5 1.5 0 0 0 2.475 1.56l9-9A1.5 1.5 0 0 0 18.5 10h-3.997a.5.5 0 0 1-.472-.667z\"/>"
};
function icon(n,cls=""){return ICONS[n]?`<svg class="i ${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[n]}</svg>`:""}
(()=>{
const css=document.createElement("style");css.textContent=`.i{width:1.05em;height:1.05em;vertical-align:-.18em;stroke-width:1.75;flex:none}
nav button .i{margin-right:6px;width:15px;height:15px;opacity:.85}nav button.on .i{opacity:1}
#theme .i{width:17px;height:17px}.card h3 .i{margin-right:7px;color:var(--muted)}
.btn .i{width:15px;height:15px}.btn:not(.icon) .i{margin-right:6px}.spin{animation:spin 1.2s linear infinite;animation-delay:var(--d12,0s)}
@keyframes spin{to{transform:rotate(360deg)}}
.card h3 .i.run{color:var(--good)}
.livepill{display:inline-flex;align-items:center;gap:6px;margin-left:10px;padding:2px 10px 2px 8px;border-radius:99px;font-size:12px;font-weight:600;
 background:color-mix(in srgb,var(--good) 16%,transparent);color:var(--good);vertical-align:1px}
.livepill i{width:7px;height:7px;border-radius:50%;background:var(--good);animation:pulse 1.6s ease-in-out infinite;animation-delay:var(--d16,0s)}
@keyframes pulse{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.35;transform:scale(.7)}}
.runcard .bar i{position:relative;overflow:hidden}
.runcard .bar i::after{content:"";position:absolute;inset:0;background:linear-gradient(90deg,transparent,rgba(255,255,255,.35),transparent);
 transform:translateX(-100%);animation:sheen 1.8s ease-in-out infinite;animation-delay:var(--d18,0s)}
@keyframes sheen{to{transform:translateX(100%)}}@media (prefers-reduced-motion:reduce){.spin,.livepill i,.runcard .bar i::after{animation:none}}`;
document.head.appendChild(css);
const TAB={live:"activity",queue:"list-ordered",board:"trophy",runs:"rotate-ccw-clock",usage:"chart-column"};
const H3=[[/^GPU\b/,"microchip"],[/^CPU\b/,"cpu"],[/^Memory\b/,"memory-stick"],[/^Storage\b/,"hard-drive"],[/^Running:/,"loader-circle","spin run"],
 [/^Active runs/,"activity"],[/^Queue log/,"terminal"],[/^Machine history/,"gauge"],[/^Processes/,"server"]];
function deco(){
 document.querySelectorAll("nav button[data-k]").forEach(b=>{if(!b.querySelector("svg")&&TAB[b.dataset.k])b.insertAdjacentHTML("afterbegin",icon(TAB[b.dataset.k]))});
 const t=document.getElementById("theme");if(t&&!t.querySelector("svg")){const l=document.documentElement.dataset.theme=="light";t.innerHTML=icon(l?"moon":"sun")}
 document.querySelectorAll("#live .card h3").forEach(h=>{if(h.querySelector("svg.i"))return;const m=H3.find(([r])=>r.test(h.textContent.trim()));if(!m)return;h.insertAdjacentHTML("afterbegin",icon(m[1],m[2]||""));
  /* a run in progress: spinning icon, a pulsing "In progress" badge and a moving sheen on its progress bar */
  if(m[2]){h.insertAdjacentHTML("beforeend",`<span class="livepill"><i></i>In progress</span>`);h.closest(".card")?.classList.add("runcard");
   /* the page is redrawn every 5 s: start each animation where the clock says it is, so it never jumps back */
   const c=h.closest(".card"),ph=p=>`-${Date.now()%p}ms`;c.style.setProperty("--d12",ph(1200));c.style.setProperty("--d16",ph(1600));c.style.setProperty("--d18",ph(1800))}})}
new MutationObserver(deco).observe(document.body,{childList:true,subtree:true,characterData:true});deco();
})();
