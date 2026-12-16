# HISTORY, NOT RUNNABLE: written for the database before schema 4. It reads and writes columns that no longer exist
# (`config_id`, `config.spec`), so it fails on today's database; the documented undo of what it did fails the same way.
# Kept as the record of how the November head-to-head (rounds 2 and 3) became harness tasks and imported answers.
# Do not run it.
"""Port the November head-to-head rounds 2 and 3 (multi-turn agentic + large single-shot coding + long-document
recall) into evalkit as harness tasks, and import their original answers.

  python tools/port_hard_coding.py port     # write tasks/{agent,hard_coding,long_context}/** (harness tasks)
  python tools/port_hard_coding.py import   # import the November records as <model>-imported-2026-11 samples

Suites: hard-coding-32k = round 2 (h2h2.py: 32K replies, no context management),
        hard-coding-oneshot-64k = round 2's three single-shot tasks rerun with 64K replies (run64k.py),
        hard-coding-64k = round 3 (h2h3.py: 65K context for every model, 64K single replies, history compaction).
Records: round2-regraded.jsonl, round2-single64k.jsonl, round3-regraded.jsonl, and the qwen3.8-flash-next rows
of round3.jsonl (added 2026-11-15, regraded here by regrade3.py's rule since that ran before they existed).
The harness's own case results become grader harness_cases; seeds are reproduced (2000/3000 + 100 per rep).
"""
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "harnesses" / "h2h"))
from evalkit import db, suites, tasks  # noqa: E402
from evalkit.runner import harness_row  # noqa: E402

OLD = Path.home() / "bench" / "llm-eval"
H2H2 = ["harnesses/h2h/h2h2.py"]
H2H3 = ["harnesses/h2h/h2h2.py", "harnesses/h2h/h2h3.py", "harnesses/h2h/tasks3_*.py"]
# old id -> (new id, title, harness module)
TASKS = {
    "a_inventory": ("agent.fix_inventory_order_bugs", "Agent: find and fix rounding, stock and cancel bugs in an order system", "h2h2"),
    "a_query": ("agent.extend_mini_sql_where_order_limit", "Agent: SQL-over-dicts engine: AND/OR precedence, NOT, ORDER BY, LIMIT", "h2h2"),
    "a_cache": ("agent.refactor_caches_into_base_class", "Agent: refactor LRU/TTL caches into a base class with stats", "h2h2"),
    "a_template": ("agent.improve_template_engine", "Agent: template engine: loop scoping, else, dotted lookup, filters", "h2h2"),
    "a_merge": ("agent.implement_three_way_merge", "Agent: implement diff3-style three-way merge from a spec", "h2h2"),
    "s_regex": ("hard_coding.regex_engine_without_re", "Write a regex matcher without the re module", "h2h2"),
    "s_json": ("hard_coding.strict_json_parser_without_json", "Write an RFC 8259 JSON parser without the json module", "h2h2"),
    "s_tilings": ("hard_coding.domino_tilings_huge_n", "Count domino tilings of m x n, n up to 10^18", "h2h2"),
    "l_contract": ("long_context.contract_recall_1000_clauses", "Answer 4 questions from a 1000-clause contract, with amendments", "h2h2"),
    "s_literal": ("hard_coding.literal_eval_without_ast", "Reimplement ast.literal_eval without the ast module", "h2h3"),
    "s_forbidden": ("hard_coding.count_strings_avoiding_substrings", "Count strings avoiding forbidden substrings, huge n", "h2h3"),
    "l_contract2": ("long_context.contract_recall_harder", "Answer 6 questions from a long contract, harder version", "h2h3"),
    "a_sql": ("agent.sql_engine_null_semantics", "Agent: extend a SQL engine to a README spec (NULLs, arithmetic, ...)", "h2h3"),
    "a_sheet": ("agent.fix_spreadsheet_engine", "Agent: fix a spreadsheet engine (columns past Z, staleness, cycles, ...)", "h2h3"),
}
CAT = {"agent": "agent", "single": "hard_coding", "long": "long_context"}


def port():
    import h2h2
    import h2h3
    mods = {"h2h2": h2h2, "h2h3": h2h3}
    for old, (new, title, mod) in TASKS.items():
        t = {x["id"]: x for x in mods[mod].all_tasks()}[old]
        cat, subj = new.split(".", 1)
        assert CAT[t["cat"]] == cat, (old, t["cat"])
        prompt = t.get("prompt") or (h2h2.long_doc() if old == "l_contract" else __import__("tasks3_misc").long_doc())
        spec = {"id": new, "title": title, "aka": f"{mod}:{old}",
                "labels": sorted({cat, "hard-coding", f"hard-coding-{'32k' if mod == 'h2h2' else '64k'}-set"}),
                "description": f"Runs unchanged in harnesses/h2h/{mod}.py (see PATCHES.md); the prompt file is for reading "
                               "and judging only, the harness builds the real conversation"
                               + (" with tools in a scratch project" if cat == "agent" else "") + ".",
                "prompt_file": "prompt.md",
                "harness": {"module": mod, "task": old, "files": H2H2 if mod == "h2h2" else H2H3},
                "grader": {"type": "harness_cases"}}
        d = ROOT / "tasks" / cat / subj
        d.mkdir(parents=True, exist_ok=True)
        (d / "task.yaml").write_text(yaml.safe_dump(spec, sort_keys=False, width=110))
        (d / "prompt.md").write_text(prompt)
        print("wrote", d.relative_to(ROOT))


def regrade3(rec, t, h2h3, h2h2):
    """regrade3.py's rule for an agent record the guard refused because of a test file."""
    if rec["cat"] != "agent" or not rec.get("refused") or "files" not in rec:
        return rec
    test = re.compile(r"^tests?_.*\.py$")
    d = tempfile.mkdtemp(prefix="regrade3")
    try:
        for src in (t["files"], rec["files"]):
            for k, v in src.items():
                if not test.match(k):
                    Path(d, k).write_text(v)
        g = h2h2.guard_all(d)
        if g:
            res, why = [[n, False, "refused"] for n, _ in t["cases"]], g
        else:
            res, why = h2h3.hidden(d, t)
            if why:
                res = [[n, False, why[:80]] for n, _ in t["cases"]]
        return {**rec, "results": res, "refused": why,
                "regraded": "test files dropped before guard (was refused: %s)" % rec["refused"][:80]}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def import_():
    import h2h2
    import h2h3
    con = db.connect(ROOT / "data" / "evalkit.sqlite")
    cur = tasks.sync(con, ROOT)
    allt = tasks.discover(ROOT)
    allsuites = suites.load_all(ROOT)
    t3 = {t["id"]: t for t in h2h3.all_tasks()}
    sources = [  # suite, file, round label, date, row filter
        ("hard-coding-32k", "round2-regraded.jsonl", "round 2", "2026-11-07", lambda r: True),
        ("hard-coding-oneshot-64k", "round2-single64k.jsonl", "round 2 single-shot 64K rerun", "2026-11-08", lambda r: True),
        ("hard-coding-64k", "round3-regraded.jsonl", "round 3", "2026-11-08", lambda r: True),
        ("hard-coding-64k", "round3.jsonl", "round 3 (flash-next added later)", "2026-11-15",
         lambda r: r["model"] == "qwen3.8-flash-next"),
    ]
    for suite, fname, label, date, keep in sources:
        s = suites.resolve(suite, allsuites, allt)
        path = OLD / fname
        rows = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
        rows = [r for r in rows if keep(r)]
        env_id = db.upsert_hashed(con, "environment", None, {
            "legacy": f"November head-to-head {label}", "hostname": "desktop", "date": date,
            "note": "RTX 3090, models via llama-swap on :8080 (~/llm/config.yaml at the time); llama.cpp build not recorded"})
        by_old = {old: new for old, (new, _, _) in TASKS.items()}
        tv_rows = {r["task_id"]: r for r in con.execute("SELECT * FROM task_version WHERE is_current=1")}
        for model in sorted({r["model"] for r in rows}):
            name = {"gemma-4-26b": "gemma-4-26b-a4b"}.get(model, model) + "-imported-2026-11"
            cfg_id = db.upsert_hashed(con, "config", name, {
                "name": name, "description": f"{model} answers imported from the November head-to-head "
                                             "(llama-swap, server-default sampling); cannot be rerun",
                "model": model, "endpoint": {"type": "imported", "via": "llama-swap", "url": "http://localhost:8080/v1"}})
            if con.execute("SELECT 1 FROM run WHERE config_id=? AND notes=?", (cfg_id, f"imported from {fname}")).fetchone():
                print(f"{suite} {model}: already imported from {fname}")
                continue
            t0 = path.stat().st_mtime
            run_id = con.execute(
                "INSERT INTO run(suite, suite_spec, config_id, environment_id, params_hash, argv, evalkit_commit,"
                " started_at, finished_at, status, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (suite, db.jdump(s), cfg_id, env_id, s["params_hash"], db.jdump(sys.argv), None, t0, t0, "done",
                 f"imported from {fname}")).lastrowid
            k = 0
            for r in (x for x in rows if x["model"] == model):
                if fname == "round3.jsonl":
                    r = regrade3(r, t3[r["id"]], h2h3, h2h2)
                new = by_old[r["id"]]
                if new not in s["task_ids"]:
                    continue
                tv = tv_rows[new]
                rep = int(r["rep"]) + 1
                seed = s["params"]["seed"] + (rep - 1) * s["params"].get("seed_step", 1)
                row = harness_row(r)
                row.update(run_id=run_id, task_version_id=tv["id"], config_id=cfg_id, params_hash=s["params_hash"],
                           params=db.jdump(s["params"]), rep=rep, started_at=t0, wall_s=r.get("wall"),
                           request=db.jdump({"harness": TASKS[r["id"]][2], "task": r["id"], "model": model,
                                             "seed": seed, "imported_from": fname}))
                sid = con.execute(f"INSERT INTO sample({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                                  list(row.values())).lastrowid
                res = r.get("results") or []
                ok = sum(bool(x[1]) for x in res)
                con.execute("INSERT OR IGNORE INTO grade(sample_id, grader, grader_version, score, passed, details,"
                            " created_at) VALUES (?,?,?,?,?,?,?)",
                            (sid, "original_grade", f"h2h-{fname}", ok / len(res) if res else 0.0,
                             int(bool(res) and ok == len(res)), db.jdump({"source": fname, "passed": ok, "total": len(res)}),
                             time.time()))
                k += 1
            con.commit()
            print(f"{suite} {model}: {k} samples from {fname} (run {run_id})")


if __name__ == "__main__":
    {"port": port, "import": import_}[sys.argv[1]]()
