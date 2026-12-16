"""The views: the only definition of which answers count, their grade, n/a, what is still to run, and the numbers
the report and the dashboard show. Every connection evalkit opens (db.connect) gets TEMP copies made from the code
that runs, so evalkit reads with its own rules whatever the file holds; `evalkit migrate` and `evalkit sync` store
them in the file too (create_views), for readers outside evalkit (Datasette, sqlite3, the dashboard).

The answer ledger (one row per answer, see SCHEMA.md "What counts"):
  answer_state     the state of every answer: valid, out of date (task, config, answer format), n/a, done
  fact_answer      answer_state + newest + counts + primary grade + grading state + measurements
  fact_grade, fact_run, v_grade_latest, v_primary_grade
Scopes (a suite or a collection) and their numbers:
  suite_version_slot, scope_slot, scope_expected, scope_answer, leaderboard, leaderboard_task,
  leaderboard_category, leaderboard_task_mean, benchmark_item, benchmark_score, benchmark_config,
  benchmark_coverage
What a config cannot take and what is still to run: config_task_na, config_na_kind, to_run
Dimensions: dim_model, dim_config, dim_config_version, dim_task, dim_task_version, dim_suite_version,
  dim_collection, dim_scope_member, dim_environment, dim_grader, dim_date.
"""
import json

from . import graders, support

NA_WHY, NA_KIND = support.na_sql("cs", "tv")
NEEDS = support.needs_sql("tv")
# the graders of a task version, one row per grader in spec order (j.key) and its type
SPEC_GRADERS = ("json_each(CASE json_type({tv}.spec, '$.grader') WHEN 'array' THEN json_extract({tv}.spec, '$.grader')"
                " ELSE json_array(json_extract({tv}.spec, '$.grader')) END)")


def kind_sql(grader: str) -> str:
    """SQL for the kind of a grader name or spec type (graders.KIND); NULL for graders that do not grade."""
    cases = " ".join(f"WHEN '{g}' THEN '{k}'" for g, k in graders.KIND.items() if k)
    return f"CASE {grader} {cases} END"


def passed_sql(grader: str, score: str, passed: str) -> str:
    """SQL for `passed` of a grade by its grader's pass rule (graders.PASS_RULE)."""
    cases = " ".join(f"WHEN '{g}' THEN ({graders.PASS_SQL[r].format(score=score, passed=passed)})"
                     for g, r in graders.PASS_RULE.items())
    return f"CASE WHEN {score} IS NULL AND {passed} IS NULL THEN NULL ELSE CASE {grader} {cases} ELSE {passed} END END"


def grades_as_sql(spec_type: str, grader: str) -> str:
    """SQL for the precedence (1 first) of a grade by grader name `grader` for a task spec of type `spec_type`
    (graders.GRADES_AS); NULL when that grader does not grade that type."""
    def names(ns):
        return ", ".join(f"'{n}'" for n in ns)
    cases = " ".join(f"WHEN {spec_type} = '{t}' AND {grader} IN ({names(tier)}) THEN {i}"
                     for t, tiers in graders.GRADES_AS.items() for i, tier in enumerate(tiers, 1))
    return (f"(CASE {cases} WHEN {spec_type} NOT IN ({names(graders.GRADES_AS)}) AND {grader} = {spec_type} THEN 1"
            f" END)")


# the precedence of grade g for spec j (SPEC_GRADERS), NULL when g does not grade it
GRADES_SPEC = grades_as_sql("json_extract(j.value, '$.type')", "g.grader")
# the correction of grade {grade} that counts: its latest (table grade_override)
LATEST_OVERRIDE = ("(SELECT o.id FROM grade_override o WHERE o.grade_id = {grade}.id"
                   " ORDER BY o.created_at DESC, o.id DESC LIMIT 1)")
# a grade's score, passed and details with that correction applied: o is the joined grade_override row
CORRECTED = {c: f"CASE WHEN o.id IS NULL THEN {{g}}.{c} ELSE o.{c} END" for c in ("score", "passed", "details")}


# One definition of a scope's numbers, for every grouping: the leaderboards, `evalkit report --by ...`, the heat map.
AGGREGATES = """COUNT(*) AS answers, SUM(f.score IS NOT NULL) AS graded, AVG(f.score) AS score,
       AVG(CASE WHEN f.score IS NOT NULL THEN f.passed END) AS pass, AVG(f.gen_tps) AS tps, AVG(f.wall_s) AS wall,
       AVG(f.gen_tokens) AS tokens, NULLIF(MAX(COALESCE(f.vram_peak_mib, 0)), 0) AS vram,
       AVG(f.gpu_energy_j) AS energy_j, AVG(f.draft_accept_rate) AS draft_accept,
       SUM(f.outdated_config OR f.outdated_format) AS out_of_date, MAX(f.started_at) AS last,
       MIN(f.imported) AS imported, SUM(f.imported) AS imported_answers"""
GROUPS = {None: None, "task": "f.task_id", "category": "f.category", "suite": "f.scope_suite",
          "label": "COALESCE(lab.value, '(none)')"}


def leaderboard_sql(by=None, all_versions=False) -> str:
    """Numbers per scope and config (and per `by`: task, category, suite or label) over the answers that count.
    all_versions: also answers to older versions of a question (each version's newest), as `report --all-versions`.
    It groups by the key's expression, not by the alias `key`: json_each has a column of that name."""
    key = GROUPS[by]
    counts = "f.counts_all_versions" if all_versions else "f.counts"
    label = " LEFT JOIN task_version ltv ON ltv.id = f.task_version_id LEFT JOIN json_each(ltv.labels) lab" \
        if by == "label" else ""
    return (f"SELECT f.scope, f.config_id, f.config, {key + ' AS key, ' if key else ''}{AGGREGATES}"
            f" FROM scope_answer f{label} WHERE {counts} GROUP BY f.scope, f.config_id{', ' + key if key else ''}")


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
       c.created_at AS config_created_at, cs.vision, cs.context AS support_context
FROM config c
LEFT JOIN config_version cv ON cv.id = (SELECT v.id FROM config_version v WHERE v.config_id = c.id
                                        ORDER BY COALESCE(v.is_current, 1) DESC, v.version DESC LIMIT 1)
LEFT JOIN config_version_info ci ON ci.config_version_id = cv.id LEFT JOIN dim_model m ON m.model_id = ci.model_id
LEFT JOIN config_support cs ON cs.name = c.name""",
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
    # needs_*: what the question needs as input (evalkit/support.py); gradable: it has a grader that grades
    "dim_task_version": f"""
SELECT tv.id AS task_version_id, tv.task_id, tv.version AS task_version, tv.is_current, tv.difficulty, tv.labels,
       t.category, t.title, tv.prompt, tv.golden, json_extract(tv.spec, '$.grader') AS grader_spec,
       json_extract(tv.spec, '$.harness.module') AS harness, tv.created_at AS task_version_created_at,
       {NEEDS['vision']} AS needs_vision, {NEEDS['context']} AS needs_context, {NEEDS['long_context']} AS long_context,
       EXISTS (SELECT 1 FROM {SPEC_GRADERS.format(tv='tv')} j
               WHERE {kind_sql("json_extract(j.value, '$.type')")} IS NOT NULL) AS gradable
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
    # a scope is what a leaderboard or report is about: a suite (its own only member) or a collection (its suites,
    # flattened, in order)
    "dim_scope_member": """
SELECT s.name AS scope, s.kind, s.description, 1 AS position, s.name AS suite, s.current_version_id AS suite_version_id
FROM suite s WHERE s.kind = 'suite'
UNION ALL
SELECT sm.collection, 'collection', c.description, sm.position, sm.member, m.current_version_id
FROM suite_member sm JOIN suite c ON c.name = sm.collection JOIN suite m ON m.name = sm.member""",
    "dim_environment": """
SELECT e.id AS environment_id, json_extract(e.spec, '$.hostname') AS hostname, json_extract(e.spec, '$.kernel') AS kernel,
       json_extract(e.spec, '$.cpu') AS cpu, json_extract(e.spec, '$.mem_gib') AS mem_gib,
       json_extract(e.spec, '$.gpus[0].name') AS gpu, json_extract(e.spec, '$.gpus[0].driver') AS gpu_driver,
       json_extract(e.spec, '$.gpus[0].power_limit') AS gpu_power_limit, json_extract(e.spec, '$.cuda_driver') AS cuda,
       json_extract(e.spec, '$.legacy') AS imported_from, e.spec, e.created_at AS environment_created_at
FROM environment e""",
    # current_format: a version of the form <grader>@<hash8> (graders.version_of); older grades have other forms, and
    # human and imported grades keep the version they were given
    "dim_grader": f"""
SELECT DISTINCT grader, grader_version, judge_model, {kind_sql('grader')} AS grader_kind,
       CASE grader {' '.join(f"WHEN '{g}' THEN '{r}'" for g, r in graders.PASS_RULE.items())} END AS pass_rule,
       (grader_version LIKE grader || '@%') AS current_format
FROM grade""",
    "dim_date": """
SELECT DISTINCT date(started_at, 'unixepoch', 'localtime') AS day,
       strftime('%Y-W%W', started_at, 'unixepoch', 'localtime') AS week,
       strftime('%Y-%m', started_at, 'unixepoch', 'localtime') AS month
FROM sample""",
    # the latest grade per answer and grader name, with its latest correction (grade_override) applied: score, passed
    # and details are the corrected ones; override_id and override_reason name the correction
    "v_grade_latest": f"""
SELECT g.id, g.sample_id, g.grader, g.grader_version, {CORRECTED['score'].format(g='g')} AS score,
       {CORRECTED['passed'].format(g='g')} AS passed, {CORRECTED['details'].format(g='g')} AS details, g.judge_model,
       g.judge_raw, g.input_tokens, g.output_tokens, g.cost_usd, g.created_at, o.id AS override_id,
       o.reason AS override_reason
FROM (SELECT g.*, ROW_NUMBER() OVER (PARTITION BY g.sample_id, g.grader ORDER BY g.created_at DESC, g.id DESC) AS n
      FROM grade g) g
LEFT JOIN grade_override o ON o.id = {LATEST_OVERRIDE.format(grade='g')}
WHERE g.n = 1""",
    # the grade an answer is scored by: the first grader of the task's spec that has a grade; of the grader names that
    # grade it (graders.GRADES_AS), the first tier that has one, the newest within it; latest version, with its
    # correction. None when its suite does not grade. passed follows the grader's pass rule.
    "v_primary_grade": f"""
SELECT sample_id, grader, grader_version, score, {passed_sql('grader', 'score', 'passed')} AS passed, judge_model,
       override_id
FROM (SELECT s.id AS sample_id, g.grader, g.grader_version, g.score, g.passed, g.judge_model, g.override_id,
             ROW_NUMBER() OVER (PARTITION BY s.id ORDER BY j.key,
                                {GRADES_SPEC},
                                g.created_at DESC, g.id DESC) AS n
      FROM sample s JOIN task_version tv ON tv.id = s.task_version_id, {SPEC_GRADERS.format(tv='tv')} j
      JOIN v_grade_latest g ON g.sample_id = s.id
       AND {GRADES_SPEC} IS NOT NULL
      WHERE COALESCE(json_extract(s.params, '$.grade'), 1) <> 0)
WHERE n = 1""",
    # The state of every answer (SCHEMA.md "What counts"):
    #   valid            the model answered, and the answer was neither replaced by a rerun nor set aside
    #   outdated_task    made for an older version of the question
    #   outdated_config  made by an older version of its config (imported versions are never out of date)
    #   outdated_format  made without the answer format that is now enforced (sample.structured = stale)
    #   na               why its config cannot take the question (evalkit/support.py), NULL when it can
    #   done             valid, by the config's current version, the current question and format: nothing to rerun
    "answer_state": f"""
SELECT s.id AS sample_id, s.run_id, cv.config_id, c.name AS config, s.config_version_id, cv.version AS config_version,
       s.task_version_id, tv.task_id, s.params_hash, s.rep, s.started_at, s.status, s.error_kind, s.superseded_by,
       s.invalid_code, s.structured, COALESCE(ci.imported, 0) AS imported,
       CASE WHEN s.status = 'error' THEN 'error' WHEN s.superseded_by IS NOT NULL THEN 'superseded'
            WHEN s.invalid_code IS NOT NULL THEN 'invalid' ELSE 'ok' END AS state,
       (s.status = 'ok' AND s.superseded_by IS NULL AND s.invalid_code IS NULL) AS valid,
       (tv.is_current = 0) AS outdated_task,
       (COALESCE(cv.is_current, 1) = 0 AND COALESCE(ci.imported, 0) = 0) AS outdated_config,
       (COALESCE(s.structured, '') = 'stale') AS outdated_format,
       {NA_WHY} AS na, {NA_KIND} AS na_kind,
       (s.status = 'ok' AND s.superseded_by IS NULL AND s.invalid_code IS NULL AND tv.is_current = 1
        AND COALESCE(s.structured, '') <> 'stale' AND COALESCE(cv.is_current, 1) = 1
        AND COALESCE(ci.imported, 0) = 0) AS done
FROM sample s
JOIN config_version cv ON cv.id = s.config_version_id
JOIN config c ON c.id = cv.config_id
LEFT JOIN config_version_info ci ON ci.config_version_id = cv.id
JOIN task_version tv ON tv.id = s.task_version_id
LEFT JOIN config_support cs ON cs.name = c.name""",
    # is_newest: the newest valid answer per config, question version, params and rep (a config holds answers of
    # several versions: imported rows, older setups). counts: newest, the current question, not n/a; leaderboards
    # and reports count only these. An answer out of date by its config or format still counts until a rerun
    # replaces it. grading: graded | awaiting_judge, awaiting_human (that grader of its task has not graded it) |
    # awaiting_grader (no grade yet) | not_graded (its suite or task does not grade).
    "fact_answer": f"""
SELECT a.sample_id, a.run_id, r.suite, r.collection, r.suite_version_id, a.config_id, a.config, a.config_version_id,
       a.config_version, ci.model_id, a.imported, a.is_newest, a.counts, a.counts_all_versions, a.done, a.valid,
       a.state, a.outdated_task, a.outdated_config, a.outdated_format, a.na, a.na_kind,
       r.environment_id, a.task_version_id, a.task_id, t.category, a.rep, a.params_hash, a.status, a.error_kind,
       s.error_detail, a.superseded_by, s.superseded_note, a.invalid_code, s.invalid_note, a.structured,
       CASE WHEN NOT a.valid THEN NULL
            WHEN COALESCE(json_extract(s.params, '$.grade'), 1) = 0
              OR NOT EXISTS (SELECT 1 FROM {SPEC_GRADERS.format(tv='tv')} j
                             WHERE {kind_sql("json_extract(j.value, '$.type')")} IS NOT NULL) THEN 'not_graded'
            WHEN EXISTS (SELECT 1 FROM {SPEC_GRADERS.format(tv='tv')} j
                         WHERE {kind_sql("json_extract(j.value, '$.type')")} = 'judge'
                           AND NOT EXISTS (SELECT 1 FROM grade g WHERE g.sample_id = s.id
                                           AND {GRADES_SPEC} IS NOT NULL)) THEN 'awaiting_judge'
            WHEN EXISTS (SELECT 1 FROM {SPEC_GRADERS.format(tv='tv')} j
                         WHERE {kind_sql("json_extract(j.value, '$.type')")} = 'human'
                           AND NOT EXISTS (SELECT 1 FROM grade g WHERE g.sample_id = s.id
                                           AND {GRADES_SPEC} IS NOT NULL)) THEN 'awaiting_human'
            WHEN pg.sample_id IS NOT NULL THEN 'graded' ELSE 'awaiting_grader' END AS grading,
       date(s.started_at, 'unixepoch', 'localtime') AS day, s.started_at, s.wall_s,
       s.prompt_tokens, s.gen_tokens, s.prompt_tps, s.gen_tps, s.finish_reason,
       s.draft_n, s.draft_accepted, CASE WHEN s.draft_n > 0 THEN 1.0 * s.draft_accepted / s.draft_n END AS draft_accept_rate,
       s.vram_peak_mib, s.rss_peak_mib, s.ram_used_peak_mib, s.cpu_util_avg_pct,
       s.gpu_power_avg_w, s.gpu_power_peak_w, s.gpu_energy_j,
       CASE WHEN s.gen_tokens > 0 THEN s.gpu_energy_j / s.gen_tokens END AS gpu_joule_per_token,
       s.gpu_temp_peak_c, s.gpu_util_avg_pct, s.gpu_clock_avg_mhz,
       pg.grader, pg.score, pg.passed, pg.judge_model,
       s.content, s.reasoning
FROM (SELECT x.*, x.valid AND x.is_newest AND NOT x.outdated_task AND x.na IS NULL AS counts,
             x.valid AND x.is_newest AND x.na IS NULL AS counts_all_versions
      FROM (SELECT st.*, st.valid AND ROW_NUMBER() OVER (
                     PARTITION BY st.config_id, st.task_version_id, st.params_hash, st.rep, st.valid
                     ORDER BY COALESCE(st.started_at, 0) DESC, st.sample_id DESC) = 1 AS is_newest
            FROM answer_state st) x) a
JOIN sample s ON s.id = a.sample_id
JOIN run r ON r.id = s.run_id
LEFT JOIN config_version_info ci ON ci.config_version_id = s.config_version_id
JOIN task_version tv ON tv.id = s.task_version_id
LEFT JOIN task t ON t.id = tv.task_id
LEFT JOIN v_primary_grade pg ON pg.sample_id = s.id""",
    # every grade, with its latest correction (grade_override) applied: score, passed and details are the corrected
    # ones; override_id and override_reason name the correction
    "fact_grade": f"""
SELECT g.id AS grade_id, g.sample_id, s.run_id, cv.config_id, s.config_version_id, s.task_version_id, tv.task_id,
       g.grader, g.grader_version, g.judge_model, {CORRECTED['score'].format(g='g')} AS score,
       {passed_sql('g.grader', CORRECTED['score'].format(g='g'), CORRECTED['passed'].format(g='g'))} AS passed,
       g.input_tokens, g.output_tokens, g.cost_usd, date(g.created_at, 'unixepoch', 'localtime') AS day, g.created_at,
       (l.id IS NOT NULL) AS is_latest, {CORRECTED['details'].format(g='g')} AS details, o.id AS override_id,
       o.reason AS override_reason
FROM grade g JOIN sample s ON s.id = g.sample_id JOIN task_version tv ON tv.id = s.task_version_id
JOIN config_version cv ON cv.id = s.config_version_id LEFT JOIN v_grade_latest l ON l.id = g.id
LEFT JOIN grade_override o ON o.id = {LATEST_OVERRIDE.format(grade='g')}""",
    # samples_ok: answers still valid now; samples_replaced: replaced by a later rerun (superseded_by) or set aside
    # (invalid_code); samples_failed: failed when they ran (error). score: mean primary score of the run's answers.
    "fact_run": """
SELECT r.id AS run_id, r.suite, r.collection, r.suite_version_id, cv.config_id, c.name AS config,
       r.config_version_id, cv.version AS config_version, COALESCE(ci.imported, 0) AS imported,
       (SELECT COUNT(*) FROM config_version v WHERE v.config_id = cv.config_id) AS config_versions,
       r.environment_id, r.params_hash,
       r.status, r.evalkit_commit, r.evalkit_dirty, r.notes, date(r.started_at, 'unixepoch', 'localtime') AS day, r.started_at,
       r.finished_at, r.finished_at - r.started_at AS duration_s, r.load_s,
       COUNT(s.id) AS samples,
       COALESCE(SUM(s.status = 'ok' AND s.superseded_by IS NULL AND s.invalid_code IS NULL), 0) AS samples_ok,
       COALESCE(SUM(s.superseded_by IS NOT NULL OR s.invalid_code IS NOT NULL), 0) AS samples_replaced,
       COALESCE(SUM(s.status = 'error'), 0) AS samples_failed, SUM(s.gen_tokens) AS gen_tokens,
       SUM(s.gpu_energy_j) AS gpu_energy_j, MAX(s.vram_peak_mib) AS vram_peak_mib,
       AVG(CASE WHEN s.status = 'ok' THEN pg.score END) AS score, MAX(s.started_at) AS last_sample
FROM run r JOIN config_version cv ON cv.id = r.config_version_id JOIN config c ON c.id = cv.config_id
LEFT JOIN config_version_info ci ON ci.config_version_id = cv.id
LEFT JOIN sample s ON s.run_id = r.id
LEFT JOIN v_primary_grade pg ON pg.sample_id = s.id
GROUP BY r.id""",
    # questions a config cannot take (evalkit/support.py), for every config yaml and every current question
    "config_task_na": f"""
SELECT cs.name AS config, tv.task_id, tv.id AS task_version_id, {NA_WHY} AS na, {NA_KIND} AS na_kind
FROM config_support cs JOIN task_version tv ON tv.is_current = 1
WHERE {NA_WHY} IS NOT NULL""",
    # per config: the kinds of question (vision, long_context) it cannot take one or more of, and why
    "config_na_kind": """
SELECT config, na_kind AS kind, MIN(na) AS why FROM config_task_na GROUP BY config, na_kind""",
    # every (question version, rep) a suite version asks
    "suite_version_slot": """
WITH RECURSIVE reps(rep) AS (SELECT 1 UNION ALL SELECT rep + 1 FROM reps
                             WHERE rep < (SELECT COALESCE(MAX(reps), 1) FROM suite_version))
SELECT sv.id AS suite_version_id, sv.suite, sv.params_hash, COALESCE(json_extract(sv.params, '$.grade'), 1) AS grades,
       x.task_version_id, tv.task_id, r.rep
FROM suite_version sv JOIN suite_version_task x ON x.suite_version_id = sv.id
JOIN task_version tv ON tv.id = x.task_version_id JOIN reps r ON r.rep <= sv.reps""",
    # what is still to run: a suite version's questions x reps for each config (yaml), minus the questions it
    # cannot take and minus the answers that are done. outdated_format: an answer counts for it now but is
    # rerun with the enforced answer format (the run replaces it).
    "to_run": f"""
SELECT sl.suite_version_id, sl.suite, cs.name AS config, sl.task_version_id, sl.task_id, sl.params_hash, sl.rep,
       EXISTS (SELECT 1 FROM answer_state a WHERE a.config = cs.name AND a.task_version_id = sl.task_version_id
               AND a.params_hash = sl.params_hash AND a.rep = sl.rep AND a.valid AND a.outdated_format
               AND NOT a.outdated_config AND NOT a.imported) AS outdated_format
FROM suite_version_slot sl JOIN task_version tv ON tv.id = sl.task_version_id CROSS JOIN config_support cs
WHERE {NA_WHY} IS NULL
  AND NOT EXISTS (SELECT 1 FROM answer_state a WHERE a.config = cs.name AND a.task_version_id = sl.task_version_id
                  AND a.params_hash = sl.params_hash AND a.rep = sl.rep AND a.done)""",
    # the slots of a scope (suite or collection): its suites' current versions, each (question version, params,
    # rep) once, under the first member suite that asks it
    "scope_slot": """
SELECT scope, kind, position, suite, suite_version_id, params_hash, grades, task_version_id, task_id, rep
FROM (SELECT m.scope, m.kind, m.position, m.suite, sl.suite_version_id, sl.params_hash, sl.grades,
             sl.task_version_id, sl.task_id, sl.rep,
             ROW_NUMBER() OVER (PARTITION BY m.scope, sl.params_hash, sl.task_version_id, sl.rep
                                ORDER BY m.position) AS n
      FROM dim_scope_member m JOIN suite_version_slot sl ON sl.suite_version_id = m.suite_version_id)
WHERE n = 1""",
    # how many answers a config can give in a scope: the slots of the questions it can take
    "scope_expected": """
SELECT sl.scope, cs.name AS config, COUNT(*) AS expected, COUNT(DISTINCT sl.task_id) AS tasks
FROM scope_slot sl CROSS JOIN config_support cs
WHERE NOT EXISTS (SELECT 1 FROM config_task_na n WHERE n.config = cs.name AND n.task_id = sl.task_id)
GROUP BY sl.scope, cs.name""",
    # every answer in a scope's slots (any version of the question), once per scope, with the suite that asks it
    "scope_answer": """
SELECT sl.scope, sl.suite AS scope_suite, sl.position, f.*
FROM scope_slot sl JOIN fact_answer f ON f.task_id = sl.task_id AND f.params_hash = sl.params_hash AND f.rep = sl.rep""",
    "leaderboard": f"""
SELECT b.*, e.expected FROM ({leaderboard_sql()}) b
LEFT JOIN scope_expected e ON e.scope = b.scope AND e.config = b.config""",
    "leaderboard_task": leaderboard_sql("task"),
    "leaderboard_category": leaderboard_sql("category"),
    # how hard a question is in a scope: the mean over configs of each config's mean score
    "leaderboard_task_mean": """
SELECT scope, key AS task_id, AVG(score) AS mean FROM leaderboard_task WHERE score IS NOT NULL GROUP BY scope, key""",
    # benchmark items: a gradable question asked with one set of generation params, from every graded suite
    "benchmark_item": """
SELECT sl.suite, sl.task_id, sl.params_hash, MAX(sl.rep) AS reps, t.category, t.needs_vision, t.long_context
FROM scope_slot sl JOIN dim_task_version t ON t.task_version_id = sl.task_version_id
WHERE sl.kind = 'suite' AND sl.grades <> 0 AND t.gradable
GROUP BY sl.suite, sl.task_id, sl.params_hash""",
    # each config's graded answers to a benchmark item: mean score, the reps graded, mean time and tokens
    "benchmark_score": """
SELECT f.task_id, f.params_hash, f.config, AVG(f.score) AS score, json_group_array(f.rep ORDER BY f.rep) AS reps,
       AVG(f.wall_s) AS wall, AVG(f.gen_tokens) AS tokens, AVG(f.gen_tps) AS tps, COUNT(*) AS answers
FROM fact_answer f JOIN (SELECT task_id, params_hash, MAX(reps) AS reps FROM benchmark_item GROUP BY 1, 2) i
  ON i.task_id = f.task_id AND i.params_hash = f.params_hash AND f.rep <= i.reps
WHERE f.counts AND f.score IS NOT NULL
GROUP BY f.task_id, f.params_hash, f.config""",
    "benchmark_config": """
SELECT f.config, AVG(f.gen_tps) AS tps
FROM fact_answer f JOIN (SELECT task_id, params_hash, MAX(reps) AS reps FROM benchmark_item GROUP BY 1, 2) i
  ON i.task_id = f.task_id AND i.params_hash = f.params_hash AND f.rep <= i.reps
WHERE f.counts AND f.score IS NOT NULL
GROUP BY f.config""",
    # per graded suite and config: graded answers out of the answers it can give (askable); askable 0 = it can take
    # none of the suite's questions
    "benchmark_coverage": """
SELECT bi.suite, cs.name AS config, SUM(n.task_id IS NULL) AS askable,
       SUM(n.task_id IS NULL AND g.config IS NOT NULL) AS graded
FROM benchmark_item bi
JOIN scope_slot sl ON sl.scope = bi.suite AND sl.task_id = bi.task_id AND sl.params_hash = bi.params_hash
CROSS JOIN config_support cs
LEFT JOIN config_task_na n ON n.config = cs.name AND n.task_id = sl.task_id
LEFT JOIN (SELECT DISTINCT config, task_id, params_hash, rep FROM fact_answer WHERE counts AND score IS NOT NULL) g
  ON g.config = cs.name AND g.task_id = sl.task_id AND g.params_hash = sl.params_hash AND g.rep = sl.rep
GROUP BY bi.suite, cs.name""",
}

RETIRED = ("v_sample",)   # views older versions created; create_views drops them


def valid_answers(con, sample_ids=None) -> list[int]:
    """The answers among sample_ids (all answers when None) that may be graded, in the order given: the valid ones
    (answer_state.valid). A replaced (superseded_by) or set-aside (invalid_code) answer, or a failed request, is never
    graded."""
    if sample_ids is None:
        return [r[0] for r in con.execute("SELECT sample_id FROM answer_state WHERE valid ORDER BY sample_id")]
    ok = {r[0] for r in con.execute("SELECT sample_id FROM answer_state WHERE valid AND sample_id IN"
                                    " (SELECT value FROM json_each(?))", (json.dumps(list(sample_ids)),))}
    return [i for i in sample_ids if i in ok]


def with_yaml_support(con, root):
    """For a reader that does not sync (report, estimate, dashboard): on this connection only, config_support holds
    what the config yamls say now (support.from_yaml), not what the last sync stored, so a yaml added or edited since
    then counts too. It writes nothing to the database: a TEMP table and TEMP copies of the views (names in a temp
    view resolve to temp objects first; a view in main would keep reading main.config_support). Works on a
    read-only connection."""
    con.execute("CREATE TEMP TABLE IF NOT EXISTS config_support"
                " (name TEXT PRIMARY KEY, vision INTEGER NOT NULL, context INTEGER)")
    con.execute("DELETE FROM temp.config_support")
    con.executemany("INSERT INTO temp.config_support VALUES (?, ?, ?)", support.from_yaml(root))
    temp_views(con)
    con.commit()
    return con


def temp_views(con):
    """TEMP copies of every view on this connection only, from the code as it is now. Writes nothing to the file
    (works on a read-only connection); a name in a temp view resolves to temp objects first."""
    for name, sql in VIEWS.items():
        con.execute(f"CREATE TEMP VIEW IF NOT EXISTS {name} AS {sql}")




def stored_current(con) -> bool:
    """Are the views stored in the file the ones this code makes? Read from the file itself (sqlite_master), so a
    view that other code rewrote, or a retired view still there, is not current."""
    have = {r[0]: r[1] for r in con.execute("SELECT name, sql FROM main.sqlite_master WHERE type = 'view'")
            if r[0] in VIEWS or r[0] in RETIRED}
    return have == {name: f"CREATE VIEW {name} AS {sql}" for name, sql in VIEWS.items()}


def create_views(con):
    """Store the views in the file (`evalkit migrate`, `evalkit sync`)."""
    for name in (*VIEWS, *RETIRED):
        con.execute(f"DROP VIEW IF EXISTS main.{name}")
    for name, sql in VIEWS.items():
        con.execute(f"CREATE VIEW main.{name} AS {sql}")
    con.commit()
