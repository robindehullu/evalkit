"""Star-schema views for querying (dropped and recreated on every connect, so they follow the code).
Facts: fact_answer (one row per answer), fact_grade (one per grade), fact_run (one per run).
Dimensions: dim_model, dim_config, dim_config_version, dim_task, dim_task_version, dim_suite_version, dim_environment, dim_grader, dim_date.
Each dimension is one flat view; the normalized tables behind them are listed in SCHEMA.md."""

from .db import stale_sql

VIEWS = {
    "dim_model": """
SELECT m.id AS model_id, m.name AS model, m.family, d.name AS developer, d.country AS developer_country,
       m.architecture, m.params_b, m.active_params_b, m.context_max, m.modalities, m.license, m.released, m.source
FROM model m LEFT JOIN developer d ON d.id = m.developer_id""",
    # one row per config, described by its current version (else its newest)
    "dim_config": """
SELECT c.id AS config_id, c.name AS config, cv.id AS current_version_id, cv.version AS current_version,
       (SELECT COUNT(*) FROM config_version v WHERE v.config_id = c.id) AS versions,
       ci.quant, ci.variant, ci.engine, ci.engine_build, ci.context,
       m.model_id, m.model, m.family, m.developer, m.architecture, m.params_b, m.active_params_b, m.license,
       c.label AS config_label, c.status AS config_status, c.status_note AS config_status_note,
       c.created_at AS config_created_at
FROM config c
LEFT JOIN config_version cv ON cv.id = (SELECT v.id FROM config_version v WHERE v.config_id = c.id
                                        ORDER BY COALESCE(v.is_current, 1) DESC, v.version DESC LIMIT 1)
LEFT JOIN config_version_info ci ON ci.config_version_id = cv.id LEFT JOIN dim_model m ON m.model_id = ci.model_id""",
    # one row per exact setup of a config: v1, v2 ... is_current = the one its yaml resolves to now
    "dim_config_version": """
SELECT cv.id AS config_version_id, cv.config_id, c.name AS config, cv.version AS config_version,
       COALESCE(cv.is_current, 1) AS is_current, cv.hash AS config_hash, ci.quant, ci.variant, ci.engine,
       ci.engine_build, ci.context, ci.imported, json_extract(cv.spec, '$.endpoint.type') AS endpoint_type,
       COALESCE(ci.sampling, json_extract(cv.spec, '$.sampling')) AS sampling, json_extract(cv.spec, '$.argv') AS argv,
       m.model_id, m.model, m.family, m.developer, m.architecture, m.params_b, m.active_params_b, m.license,
       c.label AS config_label, c.status AS config_status, cv.created_at AS config_version_created_at
FROM config_version cv JOIN config c ON c.id = cv.config_id
LEFT JOIN config_version_info ci ON ci.config_version_id = cv.id LEFT JOIN dim_model m ON m.model_id = ci.model_id""",
    "dim_task": """
SELECT t.id AS task_id, t.category, cat.description AS category_description, t.title, t.aka, t.path,
       t.current_version_id
FROM task t LEFT JOIN category cat ON cat.name = t.category""",
    "dim_task_version": """
SELECT tv.id AS task_version_id, tv.task_id, tv.version AS task_version, tv.is_current, tv.difficulty, tv.labels,
       t.category, t.title, tv.prompt, tv.golden, json_extract(tv.spec, '$.grader') AS grader_spec,
       json_extract(tv.spec, '$.harness.module') AS harness, tv.created_at AS task_version_created_at
FROM task_version tv LEFT JOIN task t ON t.id = tv.task_id""",
    "dim_suite_version": """
SELECT sv.id AS suite_version_id, sv.suite, sv.version AS suite_version, s.description AS suite_description,
       s.aka AS suite_aka, (s.current_version_id = sv.id) AS is_current, sv.reps, sv.params, sv.params_hash,
       sv.n_tasks, sv.note, sv.created_at AS suite_version_created_at
FROM suite_version sv LEFT JOIN suite s ON s.name = sv.suite""",
    "dim_collection": """
SELECT sm.collection, c.description AS collection_description, sm.position, sm.member AS suite,
       m.current_version_id AS suite_version_id
FROM suite_member sm JOIN suite c ON c.name = sm.collection JOIN suite m ON m.name = sm.member""",
    "dim_environment": """
SELECT e.id AS environment_id, json_extract(e.spec, '$.hostname') AS hostname, json_extract(e.spec, '$.kernel') AS kernel,
       json_extract(e.spec, '$.cpu') AS cpu, json_extract(e.spec, '$.mem_gib') AS mem_gib,
       json_extract(e.spec, '$.gpus[0].name') AS gpu, json_extract(e.spec, '$.gpus[0].driver') AS gpu_driver,
       json_extract(e.spec, '$.gpus[0].power_limit') AS gpu_power_limit, json_extract(e.spec, '$.cuda_driver') AS cuda,
       json_extract(e.spec, '$.legacy') AS imported_from, e.spec, e.created_at AS environment_created_at
FROM environment e""",
    "dim_grader": """
SELECT DISTINCT grader, grader_version, judge_model,
       CASE WHEN grader IN ('judge') THEN 'llm' WHEN grader IN ('human') THEN 'human'
            WHEN grader = 'original_grade' THEN 'imported' ELSE 'automatic' END AS grader_kind
FROM grade""",
    "dim_date": """
SELECT DISTINCT date(started_at, 'unixepoch', 'localtime') AS day,
       strftime('%Y-W%W', started_at, 'unixepoch', 'localtime') AS week,
       strftime('%Y-%m', started_at, 'unixepoch', 'localtime') AS month
FROM sample""",
    # the grade a report uses: the first grader of the task's spec that has a grade, latest version
    "v_primary_grade": """
SELECT s.id AS sample_id, g.grader, g.grader_version, g.score, g.passed, g.judge_model
FROM sample s JOIN task_version tv ON tv.id = s.task_version_id
JOIN v_grade_latest g ON g.id = (
  SELECT g2.id FROM v_grade_latest g2
  LEFT JOIN json_each(CASE json_type(tv.spec, '$.grader') WHEN 'array' THEN json_extract(tv.spec, '$.grader')
                           ELSE json_array(json_extract(tv.spec, '$.grader')) END) j
         ON json_extract(j.value, '$.type') = g2.grader
  WHERE g2.sample_id = s.id AND j.key IS NOT NULL ORDER BY j.key LIMIT 1)""",
    "fact_answer": """
SELECT s.id AS sample_id, s.run_id, r.suite, r.collection, r.suite_version_id, cv.config_id, c.name AS config,
       s.config_version_id, cv.version AS config_version, ci.model_id, COALESCE(ci.imported, 0) AS imported,
       -- a config holds answers from several versions (imported rows, older setups): is_newest marks the newest ok
       -- answer per config, question version, params and rep; leaderboards and reports count only those
       (s.status = 'ok' AND NOT EXISTS (SELECT 1 FROM sample s2 JOIN config_version cv2 ON cv2.id = s2.config_version_id
          WHERE cv2.config_id = cv.config_id AND s2.task_version_id = s.task_version_id AND s2.params_hash = s.params_hash
            AND s2.rep = s.rep AND s2.status = 'ok' AND s2.id <> s.id
            AND (COALESCE(s2.started_at, 0) > COALESCE(s.started_at, 0)
                 OR (COALESCE(s2.started_at, 0) = COALESCE(s.started_at, 0) AND s2.id > s.id)))) AS is_newest,
       r.environment_id, s.task_version_id, tv.task_id, t.category, s.rep, s.params_hash, s.status, s.error, s.structured,
       CASE WHEN s.status = 'ok' THEN """ + stale_sql() + """ ELSE 0 END AS stale,
       date(s.started_at, 'unixepoch', 'localtime') AS day, s.started_at, s.wall_s,
       s.prompt_tokens, s.gen_tokens, s.prompt_tps, s.gen_tps, s.finish_reason,
       s.draft_n, s.draft_accepted, CASE WHEN s.draft_n > 0 THEN 1.0 * s.draft_accepted / s.draft_n END AS draft_accept_rate,
       s.vram_peak_mib, s.rss_peak_mib, s.ram_used_peak_mib, s.cpu_util_avg_pct,
       s.gpu_power_avg_w, s.gpu_power_peak_w, s.gpu_energy_j,
       CASE WHEN s.gen_tokens > 0 THEN s.gpu_energy_j / s.gen_tokens END AS gpu_joule_per_token,
       s.gpu_temp_peak_c, s.gpu_util_avg_pct, s.gpu_clock_avg_mhz,
       pg.grader, pg.score, pg.passed, pg.judge_model,
       s.content, s.reasoning
FROM sample s
JOIN run r ON r.id = s.run_id
JOIN config_version cv ON cv.id = s.config_version_id
JOIN config c ON c.id = cv.config_id
LEFT JOIN config_version_info ci ON ci.config_version_id = cv.id
JOIN task_version tv ON tv.id = s.task_version_id
LEFT JOIN task t ON t.id = tv.task_id
LEFT JOIN v_primary_grade pg ON pg.sample_id = s.id""",
    "fact_grade": """
SELECT g.id AS grade_id, g.sample_id, s.run_id, cv.config_id, s.config_version_id, s.task_version_id, tv.task_id,
       g.grader, g.grader_version, g.judge_model, g.score, g.passed, g.input_tokens, g.output_tokens, g.cost_usd,
       date(g.created_at, 'unixepoch', 'localtime') AS day, g.created_at,
       (g.id = (SELECT l.id FROM v_grade_latest l WHERE l.sample_id = g.sample_id AND l.grader = g.grader)) AS is_latest,
       g.details
FROM grade g JOIN sample s ON s.id = g.sample_id JOIN task_version tv ON tv.id = s.task_version_id
JOIN config_version cv ON cv.id = s.config_version_id""",
    # samples_ok counts answers still ok now; samples_replaced the ones a later rerun replaced (superseded) or that
    # were set aside (invalid); samples_failed the ones that failed when they ran (error)
    "fact_run": """
SELECT r.id AS run_id, r.suite, r.collection, r.suite_version_id, cv.config_id, c.name AS config,
       r.config_version_id, cv.version AS config_version, COALESCE(ci.imported, 0) AS imported,
       r.environment_id, r.params_hash,
       r.status, r.evalkit_commit, r.evalkit_dirty, r.notes, date(r.started_at, 'unixepoch', 'localtime') AS day, r.started_at,
       r.finished_at, r.finished_at - r.started_at AS duration_s, r.load_s,
       COUNT(s.id) AS samples, COALESCE(SUM(s.status = 'ok'), 0) AS samples_ok,
       COALESCE(SUM(s.status IN ('superseded', 'invalid')), 0) AS samples_replaced,
       COALESCE(SUM(s.status = 'error'), 0) AS samples_failed, SUM(s.gen_tokens) AS gen_tokens,
       SUM(s.gpu_energy_j) AS gpu_energy_j, MAX(s.vram_peak_mib) AS vram_peak_mib
FROM run r JOIN config_version cv ON cv.id = r.config_version_id JOIN config c ON c.id = cv.config_id
LEFT JOIN config_version_info ci ON ci.config_version_id = cv.id
LEFT JOIN sample s ON s.run_id = r.id
GROUP BY r.id""",
}


def create_views(con):
    for name in VIEWS:
        con.execute(f"DROP VIEW IF EXISTS {name}")
    for name, sql in VIEWS.items():
        con.execute(f"CREATE VIEW {name} AS {sql}")
    con.commit()
