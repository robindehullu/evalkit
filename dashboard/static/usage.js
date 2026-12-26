/* The Usage tab: what has been asked of the machine, per day, per model and per model variant. All numbers come from /api/usage
   (the usage_* views); this file draws them. */
import {get} from "./api.js";
import {hbars, line, vbars, COLORS} from "./charts.js";
import {$, card, kpi} from "./dom.js";
import {dayShort, fmt} from "./format.js";
import {UNIT} from "./labels.js";
import {visionIcon} from "./model.js";

const open = new Set();   // the models folded out, per chart ("active_hours qwen4-35b-a3b"): they stay so over a refresh
$("#usage-body").addEventListener("toggle", e => {   // toggle does not bubble, so catch it on the way down
  const id = e.target.dataset.id;
  if (id) e.target.open ? open.add(id) : open.delete(id);
}, true);

/** the bars of one measure: each model, its variants folded in under it, both largest first; a model with one variant is
    that variant's bar alone */
function byModel(u, key) {
  const top = list => [...list].sort((a, b) => (b[key] || 0) - (a[key] || 0));
  return top(u.models).map(m => {
    const vs = top(u.variants.filter(v => v.model === m.model)), id = `${key} ${m.model}`;
    if (vs.length === 1) return {k: vs[0].variant, icons: visionIcon(vs[0].vision), v: vs[0][key]};
    const rest = v => m.name && v.startsWith(m.name + " ") ? v.slice(m.name.length + 1) : v;   // the model's row names it
    return {k: m.name ?? "Model not recorded", v: m[key], id, open: open.has(id),
      sub: vs.map(v => ({k: rest(v.variant), tip: v.variant, icons: visionIcon(v.vision), v: v[key]}))};
  });
}

export async function loadUsage() {
  const u = await get("/api/usage"), t = u.total;
  $("#usage-body").innerHTML = `<div class="grid g4">${kpi("Answers", fmt(t.answers), `${fmt(t.imported)} imported · ${t.tasks} tasks · ${t.configs} configs`)}
    ${kpi("Generated tokens", fmt(t.gen_tokens / 1e6, 2) + " M", fmt(t.prompt_tokens / 1e6, 2) + " M prompt tokens")}
    ${kpi("Active time", fmt(t.active_hours, 1) + " h", "working on tasks; not loading, idling, studies or parallel tests")}${kpi("GPU energy", t.kwh ? fmt(t.kwh, 2) + " kWh" : "–", "measured since the new sampler")}
    ${kpi("Grades", fmt(t.grades), u.graders.map(g => `${g.grader} ${g.n}`).join(" · "))}${kpi("Waiting for the judge", fmt(u.judge_waiting), "grade them in a Claude Code session")}</div>
    <div class="grid g2" style="margin-top:16px">
    ${card("Answers per day", vbars(u.days.map(d => ({k: dayShort(d.day), v: d.answers})), {title: "Answers per day"}))}
    ${card("Generated tokens per day", vbars(u.days.map(d => ({k: dayShort(d.day), v: d.gen_tokens || 0})), {yfmt: x => fmt(x / 1e3) + "k", title: "Generated tokens per day"}))}
    ${card("Active time per day (h)", line([{name: "active hours", pts: u.days.map((d, i) => [i, d.active_hours]), area: true}], {labels: u.days.map(d => dayShort(d.day)), yfmt: x => fmt(x, 1)}))}
    ${card("Active time by model (h)", hbars(byModel(u, "active_hours")))}
    ${card(`Mean generation speed by model (${UNIT.tps})`, hbars(byModel(u, "tps"), {color: () => COLORS[1]}))}
    ${card("Generated tokens by model", hbars(byModel(u, "gen_tokens"), {fmtv: x => fmt(x / 1e3) + "k", color: () => COLORS[2]}))}</div>`;
}
