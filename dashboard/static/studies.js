/* The Studies tab: one study run (evalkit/explore.py) as explore.summary gives it, the pick per group with its
   candidates, and the picks against the anchor. It shows the values summary() returns, as `evalkit explore NAME
   --report` prints them; it ranks, judges and sums nothing. API: /api/studies (the runs), /api/study?run=N. */
import {get} from "./api.js";
import {$, card, showError} from "./dom.js";
import {ago, dt, esc, fmt} from "./format.js";
import {UNIT} from "./labels.js";

let chosen = null, listKey = "";

const num = (x, d = 1) => fmt(x, d);
const gib = mib => mib == null ? "–" : fmt(mib / 1024, 1);
const diff = c => c && c.margin != null ? `${c.difference >= 0 ? "+" : "−"}${fmt(Math.abs(c.difference), 3)} ± ${fmt(c.margin, 3)}` : null;
const depths = rows => [...new Set(rows.flatMap(r => Object.keys(r.prefill)))].map(Number).sort((a, b) => a - b);

/** the text loss of a candidate against the reference: the difference with its margin, and how many predictions the reference was sure of changed */
function scoreCell(r) {
  if (r.is_reference) return `<span class="muted">reference</span>`;
  const c = r.score, d = diff(c);
  if (!c) return `<span class="muted" title="${esc(r.score_note || "")}">–</span>`;
  const changed = c.sure != null ? `<div class="tag" title="predictions where the reference was sure (top two at least 0.5 apart) that the candidate changed">${c.changed} of ${c.sure} changed</div>` : "";
  return `<span title="${c.n} positions; KL ${c.kl == null ? "–" : fmt(c.kl, 4)}">${d ?? "margin too wide"}</span>${changed}`;
}

const recallCell = r => !r.recall_needed ? `<span class="muted">–</span>` :
  r.recall === true ? "pass" : r.recall === false ? `<b class="err">fail</b>` : `<span class="muted">needed</span>`;

const qualityCell = r => r.is_reference ? `<span class="muted">reference</span>`
  : `<span class="${r.quality === "differs" ? "err" : r.quality === "not measured" ? "muted" : ""}" title="${esc(r.quality_why)}">${esc(r.quality)}</span>`;

/** what the weighted speed is made of, in words */
const weights = o => [...(o.decode ? [`generation speed ×${o.decode}`] : []),
  ...Object.entries(o.prefill || {}).map(([d, w]) => `prompt speed at ${fmt(d / 1024)}k ×${w}`)].join(", ");

const outCell = r => r.out_reason ? `<span title="${esc(r.out_reason)}">out after r${r.out_after_round}</span>` : "in";

function group(name, g, ds, objective) {
  const rows = g.rows, p = g.pick;
  const head = ["candidate", ...(objective ? ["weighted speed"] : []), "rounds", `generation speed (${UNIT.tps})`, ...ds.map(d => `prompt speed @${fmt(d / 1024)}k (${UNIT.tps})`),
    "RAM held GiB", "VRAM GiB", "quality", "text loss vs reference", "pending", "recall", "KL", "race"];
  const body = rows.map(r => `<tr><td title="${esc(Object.entries(r.axes).map(([k, v]) => `${k}: ${v}`).join(", "))}">${esc(r.name)}</td>
    ${objective ? `<td class="n"><b>${num(r.merit, 3)}</b></td>` : ""}<td class="n">${r.rounds}</td><td class="n">${num(r.decode_tps)}</td>
    ${ds.map(d => `<td class="n">${num((r.prefill[d] || {}).prompt_tps, 0)}</td>`).join("")}
    <td class="n">${gib(r.ram_held_mib)}</td><td class="n">${gib(r.vram_mib)}</td><td>${qualityCell(r)}</td><td class="n">${scoreCell(r)}</td>
    <td>${r.pending ? "pending" : `<span class="muted">–</span>`}</td><td>${recallCell(r)}</td>
    <td class="n">${r.kl ? fmt(r.kl.kl, 5) : "–"}</td><td>${outCell(r)}</td></tr>`).join("");
  const why = rows.filter(r => !r.is_reference).map(r => `<div class="tag"><b>${esc(r.name)}</b>: ${esc(r.quality)}: ${esc(r.quality_why)}</div>`).join("");
  const alts = ((p || {}).alternatives || []).map(a => `<div class="tag">trade-off: ${esc(a)}</div>`).join("");
  const stable = g.reference_stable === false ? `<div class="tag warn">The reference's own greedy answers changed between rounds: its server is not deterministic.</div>` : "";
  return card(esc(name), `${p ? `<div><b>Pick: ${esc(p.name)}</b> <span class="muted">${esc(p.why)}</span></div>${alts}`
      : `<div class="muted">No pick yet: no complete candidate whose quality may win.</div>`}
    <div style="overflow-x:auto;margin-top:10px"><table><tr>${head.map((h, i) => `<th class="${i && h !== "quality" && h !== "pending" && h !== "recall" && h !== "race" ? "n" : ""}">${h}</th>`).join("")}</tr>${body}</table></div>
    <div style="margin-top:8px">${why}${stable}
    <div class="tag" style="margin-top:6px">text loss vs reference: difference of the fixed text's mean −log p from the reference's, ± its 95% margin; positive is worse. holds: no loss beyond the margin, and at most ${g.loss_max} with it. KL within ${g.kl_max} counts as the same.</div></div>`, "margin-top:16px");
}

function anchorCard(a) {
  const rows = Object.entries(a.groups).filter(([g]) => g !== a.group).map(([g, x]) => {
    const c = x.score, sc = diff(c) ? `${diff(c)} on ${c.n} positions` : esc(x.note || "–");
    const sp = x.speed_ratio != null ? `${fmt(x.speed_ratio, 2)}x` : "–";
    return `<tr><td>${esc(g)}</td><td>${esc(x.pick ?? "–")}</td><td class="n">${sc}</td><td class="n">${sp}</td>
      <td class="n">${x.ram_held_mib == null ? "–" : (x.ram_held_mib >= 0 ? "+" : "−") + gib(Math.abs(x.ram_held_mib))}</td>
      <td>${x.same_weights == null ? "" : x.same_weights ? "same" : "other weights too: engine and weights compared together"}</td></tr>`;
  }).join("");
  return card(`Picks against the anchor, ${esc(a.group)}'s pick ${esc(a.pick ?? "(none yet)")}`,
    `<table><tr><th>group</th><th>pick</th><th class="n">text loss vs anchor</th><th class="n">speed vs anchor</th><th class="n">RAM held GiB</th><th>weights</th></tr>${rows}</table>`, "margin-top:16px");
}

/** how far a study in progress is (one entry of /api/live "studies"): the Runs tab shows it */
export function studyProgress(e) {
  const f = e.starts_total ? Math.min(1, e.starts_done / e.starts_total) : 0, l = e.last;
  return `<div class="prog"><div class="bar"><i style="width:${100 * f}%;background:var(--good)"></i></div><b title="${e.starts_done} of ${e.starts_total} server starts">${e.starts_done}/${e.starts_total}</b></div>
    <div class="tag" style="margin-top:6px">${e.starts_done} of ${e.starts_total} server starts (${e.candidates} candidates${e.dropped ? `, ${e.dropped} stopped by the race` : ""}; later stages may add more) · study run #${e.id}${l ? ` · last probe ${ago(l.started_at)}` : ""}</div>
    ${l ? `<div class="tag" style="margin-top:6px">now: ${esc(l.grp)}/${esc(l.name)}, round ${l.round}, ${esc(l.probe)}${l.gen_tps ? ` · ${fmt(l.gen_tps, 1)} ${UNIT.tps}` : ""}</div>` : ""}
    ${e.notes ? `<div class="muted" style="margin-top:6px">${esc(e.notes)}</div>` : ""}`;
}

export async function loadStudies() {
  const list = await get("/api/studies"), pick = $("#study-run");
  const key = JSON.stringify(list.map(r => [r.id, r.status]));
  if (key !== listKey) {
    listKey = key;
    pick.innerHTML = list.map(r => `<option value="${r.id}">${r.variant ? esc(r.variant) + " · " : ""}${esc(r.study)} · run ${r.id} · ${esc(r.status)}${r.live ? " (live)" : ""} · ${dt(r.started_at)}</option>`).join("");
    if (chosen == null || !list.some(r => r.id === chosen)) chosen = list.length ? list[0].id : null;
  }
  pick.value = chosen ?? "";
  if (chosen == null) { $("#study-body").innerHTML = `<div class="empty">No study has run yet.</div>`; return; }
  const s = await get(`/api/study?run=${chosen}`), spec = JSON.parse(s.run.spec || "{}"), objective = spec.objective;
  $("#study-body").innerHTML = `<div class="tag" style="margin:12px 0">study ${esc(s.run.study)}${s.variant ? ` of ${esc(s.variant)}` : ""}, run ${s.run.id} (${esc(s.run.status)}, started ${dt(s.run.started_at)}, ${s.run.rounds} rounds)
      ${objective ? `<br>weighted speed: speed against the reference (1.000, higher is faster), from ${esc(weights(objective))}` : ""}</div>` +
    Object.entries(s.groups).map(([name, g]) => group(name, g, depths(g.rows), objective)).join("") + (s.anchor ? anchorCard(s.anchor) : "");
}

export function initStudies() {
  $("#study-run").onchange = e => { chosen = +e.target.value; loadStudies().catch(err => showError("studies", err)); };
}
