"""The views: the only definition of which answers count, their grade, n/a, what is still to run, and the numbers
the report and the dashboard show. Every connection evalkit opens (db.connect) gets TEMP copies made from the code
that runs, so evalkit reads with its own rules whatever the file holds; `evalkit migrate` and `evalkit sync` store
them in the file too (create_views), for readers outside evalkit (Datasette, sqlite3, the dashboard).

The answer ledger (one row per answer, see SCHEMA.md "What counts"):
  answer_state     the state of every answer: valid, out of date (task, config, answer format), n/a, done
  fact_answer      answer_state + newest + counts + primary grade + grading state + measurements
  fact_grade, fact_run (with live: the GPU lease is held for it), v_grade_latest, v_primary_grade
Studies: study_run (explore_run with live). Parallel tests: parallel_test_run (parallel_run with live)
Scopes (a suite or a collection) and their numbers:
  suite_version_slot, scope_slot, scope_expected, scope_answer, leaderboard, leaderboard_task,
  leaderboard_category, leaderboard_group, leaderboard_task_mean, benchmark_item, benchmark_score, benchmark_config
What a config cannot take and what is still to run: config_task_na, config_na_kind, to_run
What the dashboard shows: config_variant, config_summary, scope_summary, leaderboard_variant, scope_cannot_take, usage_day,
  usage_total, usage_grader, usage_config, usage_variant, usage_model, task_mean, run_answer, run_todo, run_progress
Dimensions: dim_model, dim_config, dim_config_version, dim_task_version, dim_scope_member, dim_grader.
"""
import json

from . import catalog, graders, runqueue, support

LIVE = runqueue.live_sql("l")   # the lease `l` has not expired (the worker deletes those whose holder is gone)
NA_WHY, NA_KIND = support.na_sql("cs", "tv")
VALID = "(s.status = 'ok' AND s.superseded_by IS NULL AND s.invalid_code IS NULL)"
NEEDS = support.needs_json_sql("tv")
# The context of version cv may have made a difference to its answer o, now that config c has another: the reply filled
# it, an agent's history was shortened for it, or the answer is longer than the context c has now (an agent task's turns
# count together, so this can say yes too often). Also when nobody knows how the answer ended, and in a suite that does
# not grade, which measures the setup itself, its memory too.
CONTEXT_TOUCHED = """(o.ended_by IS NULL OR o.ended_by = 'context' OR COALESCE(json_extract(o.params, '$.grade'), 1) = 0
  OR COALESCE(json_extract(o.extra, '$.harness_record.compactions'), 0) > 0
  OR (c.context < json_extract(cv.spec, '$.settings.context')
      AND COALESCE(o.prompt_tokens, 0) + COALESCE(o.gen_tokens, 0) > c.context))"""


def kept_sql(kept: str = "cv.kept") -> str:
    """SQL: answer s of version cv, which is not its config's current one, counts as made by it. `kept`: that version's
    answers are kept (db.keep_answers) and its context touched no rep of the question. Replaced reps are looked at
    too, so that the others stay out of date once the first has run again."""
    return (f"({kept} AND NOT EXISTS (SELECT 1 FROM sample o WHERE o.config_version_id = s.config_version_id"
            " AND o.task_version_id = s.task_version_id AND o.params_hash = s.params_hash AND o.status = 'ok'"
            f" AND {CONTEXT_TOUCHED}))")


# the graders of a task version, one row per grader in spec order (j.key) and its type
SPEC_GRADERS = ("json_each(CASE json_type({tv}.spec, '$.grader') WHEN 'array' THEN json_extract({tv}.spec, '$.grader')"
                " ELSE json_array(json_extract({tv}.spec, '$.grader')) END)")


def kind_sql(grader: str) -> str:
    """SQL for the kind of a grader name or spec type (graders.KIND); NULL for graders that do not grade."""
    cases = " ".join(f"WHEN '{g}' THEN '{k}'" for g, k in graders.KIND.items() if k)
    return f"CASE {grader} {cases} END"


def spec_type_sql(grader: str) -> str:
    """SQL for the spec type whose grades are stored under grader name `grader` (graders.GRADES_AS: judge_cc and
    judge grade `judge`); a name no spec type lists is its own."""
    cases = " ".join(f"WHEN '{n}' THEN '{t}'" for t in graders.GRADES_AS for n in graders.names_of(t))
    return f"CASE {grader} {cases} ELSE {grader} END"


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
# what the Usage page leaves out: test configs (status `test`), evalkit's own pipeline tests
TEST_CONFIG_IDS = "SELECT id FROM config WHERE status = 'test'"
USAGE_ANSWER = "config NOT IN (SELECT name FROM config WHERE status = 'test')"   # on fact_answer
USAGE_GRADES = ("FROM grade g JOIN sample s ON s.id = g.sample_id JOIN config_version cv ON cv.id = s.config_version_id"
                f" WHERE cv.config_id NOT IN ({TEST_CONFIG_IDS})")
# the correction of grade {grade} that counts: its latest (table grade_override)
LATEST_OVERRIDE = ("(SELECT o.id FROM grade_override o WHERE o.grade_id = {grade}.id"
                   " ORDER BY o.created_at DESC, o.id DESC LIMIT 1)")
# a grade's score, passed and details with that correction applied: o is the joined grade_override row
CORRECTED = {c: f"CASE WHEN o.id IS NULL THEN {{g}}.{c} ELSE o.{c} END" for c in ("score", "passed", "details")}


# The build a run used: its own record (run.engine_build), else, for runs from before that column, its config
# version's build, which was then the only one (or for a server evalkit did not start, what its answers reported)
RUN_BUILD = ("CASE WHEN r.engine_build IS NOT NULL THEN COALESCE(json_extract(r.engine_build, '$.commit'), r.engine_build)"
             " ELSE ci.engine_build END")

# How long the model takes to do a task once: the geometric mean over the task's reps, so a rep that runs away counts
# for less. Over several tasks it is the plain mean of those, so a long task keeps its weight. Durations are stored to
# 0.01 s, so 0 counts as that; an answer without a duration (imported) is left out.
def reps_duration_sql(row: str, over: str = "") -> str:
    """SQL for the first half: the duration of the task whose reps are grouped, or are the window `over`."""
    return f"EXP(AVG(LN(MAX({row}.duration_s, 0.01))){over})"


# answer f still counts, and a run makes it again
OUT_OF_DATE = "f.outdated_config OR f.outdated_format OR f.outdated_limit"
# One definition of a scope's numbers, for every grouping: the leaderboards, `evalkit report --by ...`, the heat map.
# f.reps_duration_s and f.reps_timed (leaderboard_sql) are the same on every rep of a task, so each of its n timed reps
# adds 1/n of the task.
TASK_DURATION = "SUM(f.reps_duration_s / f.reps_timed) / SUM(1.0 / f.reps_timed)"
AGGREGATES = f"""COUNT(*) AS answers, SUM(f.score IS NOT NULL) AS graded, AVG(f.score) AS score,
       AVG(CASE WHEN f.score IS NOT NULL THEN f.passed END) AS pass, AVG(f.gen_tps) AS tps, {TASK_DURATION} AS task_duration_s,
       CASE WHEN AVG(f.score) > 0 THEN {TASK_DURATION} / AVG(f.score) END AS duration_per_solved_s,
       AVG(f.gen_tokens) AS tokens, NULLIF(MAX(COALESCE(f.vram_peak_mib, 0)), 0) AS vram,
       AVG(f.gpu_energy_j) AS energy_j, AVG(f.draft_accept_rate) AS draft_accept,
       SUM({OUT_OF_DATE}) AS out_of_date, MAX(f.finished_at) AS last,
       MIN(f.imported) AS imported, SUM(f.imported) AS imported_answers,
       COUNT(DISTINCT f.engine_build) AS builds"""
# what AGGREGATES reads of an answer. Not f.*: the window would sort every answer's text along
AGGREGATED = ", ".join("f." + c for c in (
    "scope", "config_id", "config", "score", "passed", "gen_tps", "gen_tokens", "vram_peak_mib", "gpu_energy_j",
    "draft_accept_rate", "outdated_config", "outdated_format", "outdated_limit", "finished_at",
    "imported", "engine_build"))
CATEGORY_GROUP = "CASE f.category " + " ".join(
    f"WHEN '{c}' THEN '{name}'" for name, cats in catalog.CATEGORY_GROUPS.items() for c in cats) + " END"
GROUPS = {None: None, "task": "f.task_id", "category": "f.category", "group": CATEGORY_GROUP, "suite": "f.scope_suite",
          "label": "COALESCE(lab.value, '(none)')"}


def dropped_sql(off, column) -> str:
    """SQL, for a WHERE: leaves out the answers or slots whose question (task_version id in `column`) needs one of the
    capabilities `off` (support.Pick.off); '' when nothing is dropped."""
    if not off:
        return ""
    needs = " OR ".join(support.CAPABILITIES[k].needs("dtv") for k in off)
    return f" AND {column} NOT IN (SELECT dtv.id FROM task_version dtv WHERE {needs})"


def leaderboard_sql(by=None, all_versions=False, off=()) -> str:
    """Numbers per scope and config (and per `by`: task, category, category group, suite or label) over the answers that count.
    all_versions: also answers to older versions of a question (each version's newest), as `report --all-versions`. off: the capabilities whose
    questions do not count (dropped_sql)."""
    key = GROUPS[by]
    counts = "f.counts_all_versions" if all_versions else "f.counts"
    label = " LEFT JOIN task_version ltv ON ltv.id = f.task_version_id LEFT JOIN json_each(ltv.labels) lab" \
        if by == "label" else ""
    reps = f"PARTITION BY f.scope, f.config_id, f.task_id, f.params_hash{', ' + key if key else ''}"
    # reps_timed is NULL on a rep without a duration, which leaves it out of both sums of TASK_DURATION
    return (f"SELECT f.scope, f.config_id, f.config, {'f.key, ' if key else ''}{AGGREGATES} FROM"
            f" (SELECT {AGGREGATED}{', ' + key + ' AS key' if key else ''}, {reps_duration_sql('f', ' OVER reps')} AS reps_duration_s,"
            f" CASE WHEN f.duration_s IS NOT NULL THEN COUNT(f.duration_s) OVER reps END AS reps_timed"
            f" FROM scope_answer f{label} WHERE {counts}{dropped_sql(off, 'f.task_version_id')} WINDOW reps AS ({reps})) f"
            f" GROUP BY f.scope, f.config_id{', f.key' if key else ''}")


def scope_leaderboard_sql(off=()) -> str:
    """The view `leaderboard`: a scope's numbers per config, with how many answers it should have and whether it is
    retired. off: as in leaderboard_sql."""
    expected = "scope_expected" if not off else f"({scope_expected_sql(off)})"
    return f"""
SELECT b.*, e.expected, COALESCE(c.retired, 0) AS retired FROM ({leaderboard_sql(off=off)}) b
LEFT JOIN {expected} e ON e.scope = b.scope AND e.config = b.config LEFT JOIN config c ON c.id = b.config_id"""


def scope_expected_sql(off=()) -> str:
    return f"""
SELECT sl.scope, cs.name AS config, COUNT(*) AS expected, COUNT(DISTINCT sl.task_id) AS tasks
FROM scope_slot sl CROSS JOIN config cs
WHERE NOT EXISTS (SELECT 1 FROM config_task_na n WHERE n.config = cs.name AND n.task_id = sl.task_id)
{dropped_sql(off, 'sl.task_version_id')} GROUP BY sl.scope, cs.name"""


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
       c.created_at AS config_created_at, cs.vision, cs.context AS support_context, cs.thinking, c.retired
FROM config c
LEFT JOIN config_version cv ON cv.id = (SELECT v.id FROM config_version v WHERE v.config_id = c.id
                                        ORDER BY v.is_current DESC, v.version DESC LIMIT 1)
LEFT JOIN config_version_info ci ON ci.config_version_id = cv.id LEFT JOIN dim_model m ON m.model_id = ci.model_id
LEFT JOIN config cs ON cs.id = c.id""",
    # one row per exact setup of a config: v1, v2 ... is_current = the one its yaml resolves to now
    "dim_config_version": """
SELECT cv.id AS config_version_id, cv.config_id, c.name AS config, cv.version AS config_version,
       cv.is_current, cv.hash AS config_hash, ci.quant, ci.variant, ci.engine,
       ci.engine_build, ci.context, (cv.provenance <> 'native') AS imported, cv.provenance,
       COALESCE(json_extract(cv.spec, '$.engine'), json_extract(cv.spec, '$.endpoint.type')) AS engine_type,
       COALESCE(ci.sampling, json_extract(cv.spec, '$.sampling')) AS sampling, json_extract(cv.spec, '$.launch.argv') AS argv,
       m.model_id, m.model, m.family, m.developer, m.architecture, m.params_b, m.active_params_b, m.license,
       c.label AS config_label, c.status AS config_status, c.retired AS config_retired,
       cv.created_at AS config_version_created_at
FROM config_version cv JOIN config c ON c.id = cv.config_id
LEFT JOIN config_version_info ci ON ci.config_version_id = cv.id LEFT JOIN dim_model m ON m.model_id = ci.model_id""",
    # needs: the capabilities the question needs (a JSON array, support.CAPABILITIES); needs_context: in tokens; gradable: it has a grader that grades.
    # expected / reference: the answer key (what automatic graders compare against / the prose the judge is shown);
    # golden: the one answer key of versions made before schema 8, kept as stored (NULL in later versions)
    "dim_task_version": f"""
SELECT tv.id AS task_version_id, tv.task_id, tv.version AS task_version, tv.is_current, tv.difficulty, tv.labels,
       t.category, t.title, tv.prompt, tv.golden, tv.expected, tv.reference,
       json_extract(tv.spec, '$.grader') AS grader_spec,
       COALESCE(json_extract(tv.spec, '$.harness.name'), json_extract(tv.spec, '$.harness.module')) AS harness, tv.created_at AS task_version_created_at,
       {NEEDS} AS needs, {support.needs_context_sql('tv')} AS needs_context,
       EXISTS (SELECT 1 FROM {SPEC_GRADERS.format(tv='tv')} j
               WHERE {kind_sql("json_extract(j.value, '$.type')")} IS NOT NULL) AS gradable
FROM task_version tv LEFT JOIN task t ON t.id = tv.task_id""",
    # a scope is what a leaderboard or report is about: a suite (its own only member) or a collection (its suites,
    # flattened, in order)
    "dim_scope_member": """
SELECT s.name AS scope, s.kind, s.description, 1 AS position, s.name AS suite, s.current_version_id AS suite_version_id
FROM suite s WHERE s.kind = 'suite' AND NOT s.retired
UNION ALL
SELECT sm.collection, 'collection', c.description, sm.position, sm.member, m.current_version_id
FROM suite_member sm JOIN suite c ON c.name = sm.collection JOIN suite m ON m.name = sm.member""",
    "dim_grader": f"""
SELECT DISTINCT grader, grader_version, judge_model, {kind_sql('grader')} AS grader_kind,
       CASE grader {' '.join(f"WHEN '{g}' THEN '{r}'" for g, r in graders.PASS_RULE.items())} END AS pass_rule
FROM grade""",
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
    #   outdated_config  made by an older version of its config (imported versions are never out of date), unless that
    #                    version differs in its context alone and the answer is kept (kept_sql); a retired
    #                    config keeps its last current version, so retiring changes no answer's state
    #   outdated_limit   held back by a reply limit evalkit no longer sets, or another rep of its task was (step 22 of
    #                    migrations.py): every rep is asked again, since a second chance for the failures alone would
    #                    raise the score
    #   imported         made elsewhere (config_version.provenance imported:<source>), provenance beside it
    #   na               why its config cannot take the question (evalkit/support.py), NULL when it can
    #   done             valid, by the config's current version (or kept for it) and the current question, not
    #                    outdated_limit: nothing to rerun
    "answer_state": f"""
SELECT s.id AS sample_id, s.run_id, cv.config_id, c.name AS config, s.config_version_id, cv.version AS config_version,
       s.task_version_id, tv.task_id, s.params_hash, s.rep, s.started_at, s.status, s.error_kind, s.superseded_by,
       s.invalid_code, s.structured, (cv.provenance <> 'native') AS imported, cv.provenance,
       CASE WHEN s.status = 'error' THEN 'error' WHEN s.superseded_by IS NOT NULL THEN 'superseded'
            WHEN s.invalid_code IS NOT NULL THEN 'invalid' ELSE 'ok' END AS state,
       {VALID} AS valid,
       (tv.is_current = 0) AS outdated_task,
       (cv.is_current = 0 AND cv.provenance = 'native' AND NOT {kept_sql()}) AS outdated_config,
       0 AS outdated_format, s.outdated_limit,
       {NA_WHY} AS na, {NA_KIND} AS na_kind,
       ({VALID} AND tv.is_current = 1
        AND cv.provenance = 'native' AND NOT s.outdated_limit
        AND (cv.is_current = 1 OR {kept_sql()})) AS done
FROM sample s
JOIN config_version cv ON cv.id = s.config_version_id
JOIN config c ON c.id = cv.config_id
JOIN task_version tv ON tv.id = s.task_version_id
LEFT JOIN config cs ON cs.id = c.id""",
    # is_newest: the newest valid answer per config, question version, params and rep (a config holds answers of
    # several versions: imported rows, older setups). counts: newest, the current question, not n/a; leaderboards
    # and reports count only these. An answer out of date by its config, format or limit still counts until a rerun
    # replaces it. grading: graded | awaiting_judge | awaiting_grader (no grade yet) | not_graded (its suite or
    # task does not grade).
    "fact_answer": f"""
SELECT a.sample_id, a.run_id, r.suite, r.collection, r.suite_version_id, a.config_id, a.config, a.config_version_id,
       a.config_version, ci.model_id, a.imported, a.is_newest, a.counts, a.counts_all_versions, a.done, a.valid,
       a.state, a.outdated_task, a.outdated_config, a.outdated_format, a.outdated_limit, a.na, a.na_kind,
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
            WHEN pg.sample_id IS NOT NULL THEN 'graded' ELSE 'awaiting_grader' END AS grading,
       date(s.started_at, 'unixepoch', 'localtime') AS day, s.started_at, s.duration_s,
       s.started_at + COALESCE(s.duration_s, 0) AS finished_at,
       s.prompt_tokens, s.gen_tokens, s.prompt_tps, s.gen_tps, s.finish_reason, s.ended_by,
       s.draft_n, s.draft_accepted, CASE WHEN s.draft_n > 0 THEN 1.0 * s.draft_accepted / s.draft_n END AS draft_accept_rate,
       s.vram_peak_mib, s.rss_peak_mib, s.ram_used_peak_mib, s.cpu_util_avg_pct,
       s.gpu_power_avg_w, s.gpu_power_peak_w, s.gpu_energy_j,
       CASE WHEN s.gen_tokens > 0 THEN s.gpu_energy_j / s.gen_tokens END AS gpu_joule_per_token,
       s.gpu_temp_peak_c, s.gpu_util_avg_pct, s.gpu_clock_avg_mhz,
       pg.grader, pg.score, pg.passed, pg.judge_model,
       s.content, s.reasoning, a.provenance, {RUN_BUILD} AS engine_build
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
    # live: running, and the GPU lease is held for it (runqueue); a crashed run keeps status running, not live.
    "fact_run": f"""
SELECT r.id AS run_id, r.suite, r.collection, r.suite_version_id, cv.config_id, c.name AS config,
       r.config_version_id, cv.version AS config_version, (cv.provenance <> 'native') AS imported,
       (SELECT COUNT(*) FROM config_version v WHERE v.config_id = cv.config_id) AS config_versions,
       r.environment_id, r.params_hash,
       r.status, r.evalkit_commit, r.evalkit_dirty, r.notes, date(r.started_at, 'unixepoch', 'localtime') AS day, r.started_at,
       r.finished_at, r.finished_at - r.started_at AS duration_s, r.load_s,
       COUNT(s.id) AS samples,
       COALESCE(SUM({VALID}), 0) AS samples_ok,
       COALESCE(SUM(s.superseded_by IS NOT NULL OR s.invalid_code IS NOT NULL), 0) AS samples_replaced,
       COALESCE(SUM(s.status = 'error'), 0) AS samples_failed, SUM(s.gen_tokens) AS gen_tokens,
       SUM(s.gpu_energy_j) AS gpu_energy_j, MAX(s.vram_peak_mib) AS vram_peak_mib,
       AVG(CASE WHEN s.status = 'ok' THEN pg.score END) AS score, MAX(s.started_at + COALESCE(s.duration_s, 0)) AS last_sample,
       cv.provenance,
       (r.status = 'running' AND EXISTS (SELECT 1 FROM lease l WHERE l.resource = 'gpu' AND l.run_id = r.id
                                         AND {LIVE})) AS live, {RUN_BUILD} AS engine_build
FROM run r JOIN config_version cv ON cv.id = r.config_version_id JOIN config c ON c.id = cv.config_id
LEFT JOIN config_version_info ci ON ci.config_version_id = r.config_version_id
LEFT JOIN sample s ON s.run_id = r.id
LEFT JOIN v_primary_grade pg ON pg.sample_id = s.id
GROUP BY r.id""",
    # one run of a study (explore_run), live like fact_run's runs
    "study_run": f"""
SELECT e.*, (e.status = 'running' AND EXISTS (SELECT 1 FROM lease l WHERE l.resource = 'gpu'
                                              AND l.explore_run_id = e.id AND {LIVE})) AS live
FROM explore_run e""",
    # one run of a parallel test (parallel_run), live the same way
    "parallel_test_run": f"""
SELECT p.*, (p.status = 'running' AND EXISTS (SELECT 1 FROM lease l WHERE l.resource = 'gpu'
                                              AND l.parallel_run_id = p.id AND {LIVE})) AS live
FROM parallel_run p""",
    # questions a config cannot take (evalkit/support.py), for every config yaml and every current question
    "config_task_na": f"""
SELECT cs.name AS config, tv.task_id, tv.id AS task_version_id, {NA_WHY} AS na, {NA_KIND} AS na_kind
FROM config cs JOIN task_version tv ON tv.is_current = 1
WHERE {NA_WHY} IS NOT NULL""",
    # per config: the kinds of question (support.CAPABILITIES) it cannot take one or more of, and why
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
    # cannot take and minus the answers that are done.
    "to_run": f"""
SELECT sl.suite_version_id, sl.suite, cs.name AS config, sl.task_version_id, sl.task_id, sl.params_hash, sl.rep,
       0 AS outdated_format
FROM suite_version_slot sl JOIN task_version tv ON tv.id = sl.task_version_id CROSS JOIN config cs
WHERE {NA_WHY} IS NULL AND NOT cs.retired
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
    "scope_expected": scope_expected_sql(),
    # every answer in a scope's slots (any version of the question), once per scope, with the suite that asks it
    "scope_answer": """
SELECT sl.scope, sl.suite AS scope_suite, sl.position, f.*
FROM scope_slot sl JOIN fact_answer f ON f.task_id = sl.task_id AND f.params_hash = sl.params_hash AND f.rep = sl.rep""",
    "leaderboard": scope_leaderboard_sql(),
    "leaderboard_task": leaderboard_sql("task"),
    "leaderboard_category": leaderboard_sql("category"),
    # the leaderboards' columns: a group of categories (catalog.CATEGORY_GROUPS)
    "leaderboard_group": leaderboard_sql("group"),
    # how hard a question is in a scope: the mean over configs of each config's mean score
    "leaderboard_task_mean": """
SELECT scope, key AS task_id, AVG(score) AS mean FROM leaderboard_task WHERE score IS NOT NULL GROUP BY scope, key""",
    # benchmark items: a gradable question asked with one set of generation params, from every graded suite
    "benchmark_item": """
SELECT sl.suite, sl.task_id, sl.params_hash, MAX(sl.rep) AS reps, t.category, t.needs
FROM scope_slot sl JOIN dim_task_version t ON t.task_version_id = sl.task_version_id
WHERE sl.kind = 'suite' AND sl.grades <> 0 AND t.gradable
GROUP BY sl.suite, sl.task_id, sl.params_hash""",
    # each config's graded answers to a benchmark item: mean score, the reps graded, how long it takes
    # to do once (reps_duration_sql), mean tokens and speed; timed: [duration, score] of each answer (curve.py)
    "benchmark_score": f"""
SELECT f.task_id, f.params_hash, f.config, AVG(f.score) AS score, json_group_array(f.rep ORDER BY f.rep) AS reps,
       {reps_duration_sql('f')} AS task_duration_s, AVG(f.gen_tokens) AS tokens, AVG(f.gen_tps) AS tps, COUNT(*) AS answers,
       json_group_array(json_array(f.duration_s, f.score)) AS timed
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
    # a config's description for the combined board: one row per config over all its versions. imported only when
    # every version is (imported = 1), has_imported when any is; the other columns are those of its newest version
    # a config's model variant (configs.variant): the name, that of the config whose file made it for a further effort,
    # else its own, and whether it takes images
    "config_variant": """
SELECT c.name AS config, COALESCE(o.label, c.label, c.name) AS variant, c.vision
FROM config c LEFT JOIN config o ON o.name = c.effort_of""",
    "config_summary": """
SELECT d.config, MAX(d.model) AS model, MAX(d.developer) AS developer, MAX(d.quant) AS quant,
       MIN(COALESCE(d.imported, 0)) AS imported, MAX(COALESCE(d.imported, 0)) AS has_imported,
       MAX(d.config_status) AS status, MAX(c.label) AS variant, MAX(c.vision) AS vision,
       MAX(c.thinking) AS thinking, MAX(c.effort) AS effort,
       MAX(v.variant) AS base_variant
FROM dim_config_version d JOIN config c ON c.name = d.config JOIN config_variant v ON v.config = d.config
GROUP BY d.config""",
    # a scope as the pages list it: its description, reps (suites), number of questions and, for a collection, its
    # suites in order (a JSON array)
    "scope_summary": """
SELECT s.name AS scope, s.kind, s.description, sv.reps,
       (SELECT COUNT(DISTINCT sl.task_id) FROM scope_slot sl WHERE sl.scope = s.name) AS n_tasks,
       CASE WHEN s.kind = 'collection' THEN
            (SELECT json_group_array(suite) FROM (SELECT m.suite FROM dim_scope_member m
                                                  WHERE m.scope = s.name ORDER BY m.position)) END AS collection
FROM suite s LEFT JOIN suite_version sv ON sv.id = s.current_version_id
WHERE NOT s.retired""",
    # the model variants of a scope's leaderboard: each of its configs with the variant it belongs to. Which one stands for
    # the variant is margin.order. Test configs are not on the leaderboards.
    "leaderboard_variant": """
SELECT DISTINCT b.scope, b.config, v.variant AS label, v.vision
FROM leaderboard b JOIN config c ON c.name = b.config JOIN config_variant v ON v.config = b.config
WHERE COALESCE(c.status, '') <> 'test'""",
    # the configs that cannot take any question of a scope (so they are not on its leaderboard), with why: the
    # reason of its first question, and their variant. Test and archived configs are left out.
    "scope_cannot_take": """
SELECT f.scope, f.config, v.label AS label, f.why
FROM (SELECT q.scope, n.config, n.na AS why,
             ROW_NUMBER() OVER (PARTITION BY q.scope, n.config ORDER BY n.task_id) AS first
      FROM (SELECT DISTINCT scope, task_id FROM scope_slot) q JOIN config_task_na n ON n.task_id = q.task_id) f
JOIN (SELECT q.scope, n.config, COUNT(DISTINCT n.task_id) AS n_na
      FROM (SELECT DISTINCT scope, task_id FROM scope_slot) q JOIN config_task_na n ON n.task_id = q.task_id
      GROUP BY q.scope, n.config) k ON k.scope = f.scope AND k.config = f.config
JOIN (SELECT scope, COUNT(DISTINCT task_id) AS n_tasks FROM scope_slot GROUP BY scope) t ON t.scope = f.scope
JOIN config v ON v.name = f.config
WHERE f.first = 1 AND k.n_na = t.n_tasks AND COALESCE(v.status, 'test') NOT IN ('test', 'archived')""",
    # Usage. answers: the answers that still count (fact_answer.valid: not failed, replaced or set aside); errors:
    # requests that failed; imported: of the answers. The sums of tokens, time and energy cover every reply a server
    # gave, replaced ones too (the machine made them). active_hours: how long models have been working on tasks, failed
    # requests included; not loading, idling, studies or parallel tests. Test configs (status `test`) are in none of them.
    "usage_day": f"""
SELECT day, SUM(valid) AS answers, SUM(status = 'error') AS errors, SUM(gen_tokens) AS gen_tokens,
       SUM(prompt_tokens) AS prompt_tokens, SUM(duration_s) / 3600.0 AS active_hours, SUM(gpu_energy_j) / 3.6e6 AS kwh,
       SUM(imported AND valid) AS imported
FROM fact_answer WHERE {USAGE_ANSWER} GROUP BY day""",
    # one row: everything the Usage page totals. What waits for the judge is graders.judge_waiting, not a view: its
    # current version is a hash of code and judging/RULES.md
    "usage_total": f"""
SELECT SUM(valid) AS answers, SUM(status = 'error') AS errors, SUM(gen_tokens) AS gen_tokens,
       SUM(prompt_tokens) AS prompt_tokens, SUM(duration_s) / 3600.0 AS active_hours, SUM(gpu_energy_j) / 3.6e6 AS kwh,
       COUNT(DISTINCT config) AS configs, COUNT(DISTINCT task_id) AS tasks, SUM(imported AND valid) AS imported,
       (SELECT COUNT(*) FROM run r JOIN config_version cv ON cv.id = r.config_version_id
        WHERE cv.config_id NOT IN ({TEST_CONFIG_IDS})) AS runs,
       (SELECT COUNT(*) {USAGE_GRADES}) AS grades
FROM fact_answer WHERE {USAGE_ANSWER}""",
    # grades per spec type: the grader names a type's grades are stored under (graders.GRADES_AS) are one line
    "usage_grader": f"""
SELECT {spec_type_sql('grader')} AS grader, COUNT(*) AS n {USAGE_GRADES} GROUP BY 1""",
    # per config: answers = those that still count, active_hours as above, and over the replies the servers gave
    # (status ok): replies = how many (the weight of the speed), gen_tokens, tps = their mean speed
    "usage_config": f"""
SELECT config, SUM(valid) AS answers, SUM(status = 'ok') AS replies,
       SUM(gen_tokens) FILTER (WHERE status = 'ok') AS gen_tokens, SUM(duration_s) / 3600.0 AS active_hours,
       AVG(gen_tps) FILTER (WHERE status = 'ok') AS tps
FROM fact_answer WHERE {USAGE_ANSWER} GROUP BY config""",
    # per model variant (config_variant): the sums of its configs; its speed is their mean speeds weighted by
    # replies (speed_replies: how many), archived configs not counted; model: the model it runs
    "usage_variant": """
SELECT variant, vision, model, answers, gen_tokens, active_hours, speed_replies,
       CASE WHEN speed_replies > 0 THEN speed_sum / speed_replies END AS tps
FROM (SELECT v.variant, v.vision, MAX(cs.model) AS model, COALESCE(SUM(u.answers), 0) AS answers,
             COALESCE(SUM(u.gen_tokens), 0) AS gen_tokens, COALESCE(SUM(u.active_hours), 0) AS active_hours,
             COALESCE(SUM(u.replies) FILTER (WHERE u.tps IS NOT NULL AND COALESCE(c.status, '') <> 'archived'), 0)
               AS speed_replies,
             SUM(u.tps * u.replies) FILTER (WHERE COALESCE(c.status, '') <> 'archived') AS speed_sum
      FROM usage_config u JOIN config c ON c.name = u.config JOIN config_variant v ON v.config = u.config LEFT JOIN config_summary cs ON cs.config = u.config
      GROUP BY v.variant, v.vision)""",
    # per model: the sums of its variants; its speed is theirs weighted by speed_replies. Variants whose model is not
    # recorded are one row with model NULL
    "usage_model": """
SELECT model, SUM(answers) AS answers, SUM(gen_tokens) AS gen_tokens, SUM(active_hours) AS active_hours,
       CASE WHEN SUM(speed_replies) > 0 THEN SUM(tps * speed_replies) / SUM(speed_replies) END AS tps
FROM usage_variant GROUP BY model""",
    # how the model variants (config_variant) do on a question asked with one set of generation params:
    # each variant's own means over its answers that count, then the mean over the variants, so each weighs the same.
    # Archived and test configs are left out. score is over the graded answers
    "task_mean": f"""
SELECT task_version_id, params_hash, task_id, COUNT(*) AS variants, SUM(answers) AS answers, AVG(score) AS score,
       AVG(task_duration_s) AS task_duration_s, AVG(tokens) AS tokens
FROM (SELECT f.task_version_id, f.params_hash, f.task_id, COUNT(*) AS answers, AVG(f.score) AS score,
             {reps_duration_sql('f')} AS task_duration_s, AVG(f.gen_tokens) AS tokens
      FROM fact_answer f JOIN config c ON c.id = f.config_id JOIN config_variant v ON v.config = c.name
      WHERE f.counts AND COALESCE(c.status, '') NOT IN ('test', 'archived')
      GROUP BY f.task_version_id, f.params_hash, v.variant, v.vision)
GROUP BY task_version_id, params_hash""",
    # A running run shows its answers as one continuous run: run_answer lists, per run, the answers of this exact
    # config version, and those kept for it (kept_sql), that count in the run's suite version (kept: made by earlier runs
    # too; an out-of-date answer format still counts until this run replaces it) and the run's own answers, failed ones too. for_run: the run
    # that shows the answer; run_id: the run that made it
    "run_answer": f"""
SELECT r.id AS for_run, f.sample_id, f.run_id, f.task_id, f.rep, f.state AS status, f.gen_tokens,
       f.gen_tps, f.duration_s, f.score, f.passed, f.started_at, f.finished_at, f.gpu_power_avg_w,
       ({OUT_OF_DATE}) AS out_of_date,
       (f.config_version_id = r.config_version_id AND f.counts AND EXISTS (
            SELECT 1 FROM suite_version_slot sl WHERE sl.suite_version_id = r.suite_version_id
            AND sl.task_version_id = f.task_version_id AND sl.params_hash = f.params_hash AND sl.rep = f.rep)) AS kept
FROM run r JOIN fact_answer f ON f.run_id = r.id
UNION ALL
SELECT r.id, f.sample_id, f.run_id, f.task_id, f.rep, f.state, f.gen_tokens, f.gen_tps, f.duration_s, f.score, f.passed,
       f.started_at, f.finished_at, f.gpu_power_avg_w, ({OUT_OF_DATE}), 1
FROM run r JOIN config_version own ON own.id = r.config_version_id
JOIN config_version v ON v.id = own.id OR (v.config_id = own.config_id AND v.kept AND own.is_current)
JOIN fact_answer f ON f.config_version_id = v.id AND f.counts AND f.run_id <> r.id
  AND (v.id = own.id OR NOT f.outdated_config)
JOIN suite_version_slot sl ON sl.suite_version_id = r.suite_version_id AND sl.task_version_id = f.task_version_id
  AND sl.params_hash = f.params_hash AND sl.rep = f.rep""",
    # what is still to run in a run, in the runner's order (rep, then task): the to_run view for its suite version
    # and config. failed: an answer failed in this run (the run does not retry it); answered: this config version
    # has a valid answer already
    "run_todo": """
SELECT r.id AS run_id, t.task_id, t.rep, t.outdated_format,
       EXISTS (SELECT 1 FROM answer_state a WHERE a.run_id = r.id AND a.task_version_id = t.task_version_id
               AND a.rep = t.rep AND a.status = 'error') AS failed,
       EXISTS (SELECT 1 FROM answer_state a WHERE a.config_version_id = r.config_version_id
               AND a.task_version_id = t.task_version_id AND a.params_hash = t.params_hash AND a.rep = t.rep
               AND a.valid) AS answered
FROM run r JOIN config_version cv ON cv.id = r.config_version_id JOIN config c ON c.id = cv.config_id
JOIN to_run t ON t.suite_version_id = r.suite_version_id AND t.config = c.name""",
    # how far a run is. total: the answers its suite version asks of its config (questions it can take x reps);
    # to_run: of those, still to run (the to_run view, as the runner counts); done = total - to_run;
    # out_of_date: of to_run, those rerun for the enforced answer format; reused: done by earlier runs and not out
    # of date; score: mean score of its kept answers; task_duration_s: how long their tasks take to do once (as on the
    # leaderboards); last: when the newest of its answers finished; rep_started_at: when the rep it is working on
    # started, which is when its own previous one ended, failed or not, else when its model had loaded (NULL until then)
    "run_progress": f"""
SELECT r.id AS run_id,
       (SELECT COUNT(*) FROM suite_version_slot sl WHERE sl.suite_version_id = r.suite_version_id AND NOT EXISTS
         (SELECT 1 FROM config_task_na n WHERE n.config = c.name AND n.task_id = sl.task_id)) AS total,
       (SELECT COUNT(*) FROM to_run t WHERE t.suite_version_id = r.suite_version_id AND t.config = c.name) AS to_run,
       (SELECT COUNT(*) FROM suite_version_slot sl WHERE sl.suite_version_id = r.suite_version_id AND NOT EXISTS
         (SELECT 1 FROM config_task_na n WHERE n.config = c.name AND n.task_id = sl.task_id))
       - (SELECT COUNT(*) FROM to_run t WHERE t.suite_version_id = r.suite_version_id AND t.config = c.name) AS done,
       (SELECT COUNT(*) FROM to_run t WHERE t.suite_version_id = r.suite_version_id AND t.config = c.name
        AND t.outdated_format) AS out_of_date,
       (SELECT COUNT(*) FROM run_answer a WHERE a.for_run = r.id AND a.kept AND a.run_id <> r.id
        AND NOT a.out_of_date) AS reused,
       (SELECT AVG(a.score) FROM run_answer a WHERE a.for_run = r.id AND a.kept) AS score,
       (SELECT AVG(t.s) FROM (SELECT {reps_duration_sql('a')} AS s FROM run_answer a
                              WHERE a.for_run = r.id AND a.kept GROUP BY a.task_id) t) AS task_duration_s,
       (SELECT MAX(a.finished_at) FROM run_answer a WHERE a.for_run = r.id) AS last,
       COALESCE((SELECT MAX(s.started_at + COALESCE(s.duration_s, 0)) FROM sample s WHERE s.run_id = r.id),
                r.started_at + r.load_s) AS rep_started_at
FROM run r JOIN config_version cv ON cv.id = r.config_version_id JOIN config c ON c.id = cv.config_id""",
}

RETIRED = ("v_sample", "dim_task", "dim_suite_version", "dim_collection", "dim_environment", "dim_date",
           "config_variant")   # views older versions created; create_views drops them


def valid_answers(con, sample_ids=None) -> list[int]:
    """The answers among sample_ids (all answers when None) that may be graded, in the order given: the valid ones
    (answer_state.valid). A replaced (superseded_by) or set-aside (invalid_code) answer, or a failed request, is never
    graded."""
    if sample_ids is None:
        return [r[0] for r in con.execute("SELECT sample_id FROM answer_state WHERE valid ORDER BY sample_id")]
    ok = {r[0] for r in con.execute("SELECT sample_id FROM answer_state WHERE valid AND sample_id IN"
                                    " (SELECT value FROM json_each(?))", (json.dumps(list(sample_ids)),))}
    return [i for i in sample_ids if i in ok]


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
