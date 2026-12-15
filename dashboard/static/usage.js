/* The Usage tab: what has been asked of the machine, per day and per model variant. All numbers come from /api/usage. */
import {get} from "./api.js";
import {hbars, line, vbars, COLORS} from "./charts.js";
import {$, card, kpi} from "./dom.js";
import {dayShort, fmt} from "./format.js";
import {cfgLabel, cfgStatus} from "./names.js";

export async function loadUsage() {
  const u = await get("/api/usage"), t = u.total;
  /* one row per model variant: the configs that share a label are added up (their speeds weighted by answers; archived configs do not count for speed) */
  const by = {};
  for (const c of u.per_config) {
    const o = by[cfgLabel(c.config)] ||= {config: cfgLabel(c.config), answers: 0, gen_tokens: 0, hours: 0, t: 0, n: 0};
    o.answers += c.answers || 0; o.gen_tokens += c.gen_tokens || 0; o.hours += c.hours || 0;
    if (c.tps != null && cfgStatus(c.config) !== "archived") { o.t += c.tps * (c.answers || 0); o.n += c.answers || 0; }
  }
  const models = Object.values(by).map(o => ({...o, tps: o.n ? o.t / o.n : null}));
  const top = key => [...models].sort((a, b) => (b[key] || 0) - (a[key] || 0));
  $("#usage-body").innerHTML = `<div class="grid g4">${kpi("Answers", fmt(t.answers), `${fmt(t.imported)} imported · ${t.tasks} tasks · ${t.configs} configs`)}
    ${kpi("Generated tokens", fmt(t.gen_tokens / 1e6, 2) + " M", fmt(t.prompt_tokens / 1e6, 2) + " M prompt tokens")}
    ${kpi("Model time", fmt(t.wall_hours, 1) + " h", "sum of answer wall time")}${kpi("GPU energy", t.kwh ? fmt(t.kwh, 2) + " kWh" : "–", "measured since the new sampler")}
    ${kpi("Grades", fmt(t.grades), u.graders.map(g => `${g.grader} ${g.n}`).join(" · "))}${kpi("Waiting for the judge", fmt(u.judge_waiting), "grade them in a Claude Code session")}</div>
    <div class="grid g2" style="margin-top:16px">
    ${card("Answers per day", vbars(u.days.map(d => ({k: dayShort(d.day), v: d.answers})), {title: "Answers per day"}))}
    ${card("Generated tokens per day", vbars(u.days.map(d => ({k: dayShort(d.day), v: d.gen_tokens || 0})), {yfmt: x => fmt(x / 1e3) + "k", title: "Generated tokens per day"}))}
    ${card("Model hours per day", line([{name: "hours", pts: u.days.map((d, i) => [i, d.wall_hours]), area: true}], {labels: u.days.map(d => dayShort(d.day)), yfmt: x => fmt(x, 1)}))}
    ${card("Model time by model variant (h, all configs)", hbars(top("hours").map(c => ({k: c.config, v: c.hours}))))}
    ${card("Average speed by model variant (tok/s, without archived configs)", hbars(top("tps").map(c => ({k: c.config, v: c.tps})), {color: () => COLORS[1]}))}
    ${card("Generated tokens by model variant (all configs)", hbars(top("gen_tokens").map(c => ({k: c.config, v: c.gen_tokens})), {fmtv: x => fmt(x / 1e3) + "k", color: () => COLORS[2]}))}</div>`;
}
