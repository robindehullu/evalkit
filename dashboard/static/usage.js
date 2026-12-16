/* The Usage tab: what has been asked of the machine, per day and per model variant. All numbers come from /api/usage
   (the usage_* views); this file draws them. */
import {get} from "./api.js";
import {hbars, line, vbars, COLORS} from "./charts.js";
import {$, card, kpi} from "./dom.js";
import {dayShort, fmt} from "./format.js";

export async function loadUsage() {
  const u = await get("/api/usage"), t = u.total;
  const top = key => [...u.variants].sort((a, b) => (b[key] || 0) - (a[key] || 0));
  $("#usage-body").innerHTML = `<div class="grid g4">${kpi("Answers", fmt(t.answers), `${fmt(t.imported)} imported · ${t.tasks} tasks · ${t.configs} configs`)}
    ${kpi("Generated tokens", fmt(t.gen_tokens / 1e6, 2) + " M", fmt(t.prompt_tokens / 1e6, 2) + " M prompt tokens")}
    ${kpi("Model time", fmt(t.wall_hours, 1) + " h", "sum of answer wall time")}${kpi("GPU energy", t.kwh ? fmt(t.kwh, 2) + " kWh" : "–", "measured since the new sampler")}
    ${kpi("Grades", fmt(t.grades), u.graders.map(g => `${g.grader} ${g.n}`).join(" · "))}${kpi("Waiting for the judge", fmt(u.judge_waiting), "grade them in a Claude Code session")}</div>
    <div class="grid g2" style="margin-top:16px">
    ${card("Answers per day", vbars(u.days.map(d => ({k: dayShort(d.day), v: d.answers})), {title: "Answers per day"}))}
    ${card("Generated tokens per day", vbars(u.days.map(d => ({k: dayShort(d.day), v: d.gen_tokens || 0})), {yfmt: x => fmt(x / 1e3) + "k", title: "Generated tokens per day"}))}
    ${card("Model hours per day", line([{name: "hours", pts: u.days.map((d, i) => [i, d.wall_hours]), area: true}], {labels: u.days.map(d => dayShort(d.day)), yfmt: x => fmt(x, 1)}))}
    ${card("Model time by model variant (h, all configs)", hbars(top("hours").map(c => ({k: c.variant, v: c.hours}))))}
    ${card("Average speed by model variant (tok/s, without archived configs)", hbars(top("tps").map(c => ({k: c.variant, v: c.tps})), {color: () => COLORS[1]}))}
    ${card("Generated tokens by model variant (all configs)", hbars(top("gen_tokens").map(c => ({k: c.variant, v: c.gen_tokens})), {fmtv: x => fmt(x / 1e3) + "k", color: () => COLORS[2]}))}</div>`;
}
