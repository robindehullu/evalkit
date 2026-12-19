"""evalkit command line. Run from the repo root (or set EVALKIT_ROOT).

Each command opens the database the way it needs it: commands that only read open it read-only and change nothing;
no command migrates or syncs as a side effect (`evalkit migrate`, `evalkit sync`)."""
import argparse
import contextlib
import getpass
import json
import os
import sys
import time
from pathlib import Path

from . import catalog, configs, db, graders, migrations, paths, report, runner, runqueue, specs, suites, sync, tasks, views


root = paths.root
db_path = paths.db_path


def datasette_argv(db_path: Path, port: int) -> list[str]:
    """`evalkit ui`: Datasette on the database, served as a normal file so new results show up while it is open."""
    import shutil
    ds = shutil.which("datasette") or str(Path(sys.executable).parent / "datasette")
    return [ds, "serve", str(db_path), "--host", "127.0.0.1", "--port", str(port),
            "--setting", "max_returned_rows", "5000"]


def con_(write=False):
    """The database, read-only unless write (db.connect)."""
    return db.connect(db_path(), readonly=not write)


def suite_samples(con, suite_name, config=None):
    r = root()
    ps = suites.parts(suite_name, suites.load_all(r), tasks.index(r))
    return list(dict.fromkeys(x["id"] for p in ps for x in report.samples_for(con, p, [config] if config else None)))


def all_samples(con):
    """Every answer that may be graded (views.valid_answers)."""
    return views.valid_answers(con)


def _worker_line(rq, q):
    """`evalkit queue list`'s first line: the worker, from runqueue.read()."""
    hold = " (on hold)" if q["paused"] else ""
    if rq.worker_alive(q):
        return f"worker: running, {q['worker'].get('status', '')}{hold}"
    if q["worker_needed"]:
        return f"worker: not running, though there is work for one: start it with `evalkit queue start`{hold}"
    if q["paused"]:
        return "worker: none; the queue is on hold: nothing starts until `evalkit queue release`"
    return "worker: none; one starts by itself when a run is queued"


def queue_command(a):
    """`evalkit queue ACTION`: the run queue (evalkit/runqueue.py)."""
    from . import runqueue as rq
    act = a.action
    if act == "add":
        if a.explore:
            print(rq.add_explore(a.explore, a.notes, a.front))
        elif a.suite and a.config:
            print(rq.add(a.suite, a.config, a.reps, a.notes, a.front))
        else:
            sys.exit("evalkit queue add: needs -s SUITE and -c CONFIG, or -e STUDY")
        if rq.on_hold():
            print("the queue is on hold: nothing starts until `evalkit queue release`")
    elif act == "list" and a.json:
        print(json.dumps(rq.status()))
    elif act == "list":
        q = rq.read()
        print(_worker_line(rq, q))
        g = rq.holder("gpu")
        if g:
            print(f"GPU: {rq.describe(g)}")
        for x in q["items"]:
            what = f"study {x['study']}" if x.get("kind") == "explore" else f"{x['suite']:<26} {x['config']}"
            print(f"#{x['id']:<4} {x['state']:<11} {what}")
    elif act == "work":
        if rq.work() == rq.RESTART:   # the code changed: go on as the new code
            sys.stdout.flush()
            sys.stderr.flush()
            os.execv(str(rq.EVALKIT), [str(rq.EVALKIT), "queue", "work"])
    elif act == "start":
        print(rq.start_worker())
    elif act in ("hold", "release"):
        getattr(rq, act)()
    elif act == "stop":
        iid = rq.stop()
        print(f"queue on hold; item #{iid} pausing" if iid else "queue on hold; nothing was running")
    elif act == "clear":
        rq.clear_finished()
    elif act == "regroup":
        print("waiting, in run order:", " ".join(f"#{i}" for i in rq.regroup()))
    elif act == "move":
        rq.move(a.id, a.step)
    elif act == "resume":
        rq.resume(a.id)
    elif act == "retry":
        print(rq.retry(a.id))
    else:
        {"pause": rq.pause, "cancel": rq.cancel, "remove": rq.remove}[act](a.id)


def builds_command(a, R):
    """`evalkit builds accept|list` (evalkit/builds.py)."""
    from . import builds
    if a.action == "list":
        rows = builds.listing(con_())
        for r in rows:
            pct = lambda x: "-" if x is None else f"{x - 1:+.1%}"
            print(f"{r['config']} v{r['version']} ({r['own']}): {r['accepted']} accepted"
                  f" {time.strftime('%F', time.localtime(r['accepted_at']))}, study {r['study']} run"
                  f" {r['explore_run_id']}: KL {r['kl']:.5f}, top-1 same {r['top1_same']:.1%}, decode"
                  f" {pct(r['speed_ratio'])}, prefill {pct(r['prefill_ratio'])}")
        if not rows:
            print("no build accepted yet")
        return
    try:
        n = builds.accept(con_(write=not a.dry_run), R, a.study, a.run, dry_run=a.dry_run)
    except KeyError as e:
        sys.exit(f"evalkit builds: {e.args[0]}")
    if not a.dry_run:
        print(f"{n} config version(s) accepted the other build")


def main(argv=None):
    p = argparse.ArgumentParser(prog="evalkit")
    sp = p.add_subparsers(dest="cmd", required=True)
    mg = sp.add_parser("migrate", help="bring the database to the schema this code needs (numbered migrations)")
    mg.add_argument("--status", action="store_true", help="show the schema version and the pending steps; change nothing")
    sy = sp.add_parser("sync", help="register new task versions, fill suites, configs and models from the repo (when due)")
    sy.add_argument("--force", action="store_true", help="sync even when nothing changed since the last sync")
    sp.add_parser("lint", help="check task, suite and config names against NAMING.md")
    ls = sp.add_parser("list"); ls.add_argument("what", choices=["tasks", "suites", "configs", "runs"])
    ls.add_argument("-s", "--suite")
    r = sp.add_parser("run"); r.add_argument("-s", "--suite", required=True); r.add_argument("-c", "--config", required=True)
    r.add_argument("--reps", type=int); r.add_argument("--dry-run", action="store_true"); r.add_argument("--notes")
    r.add_argument("--no-grade", action="store_true")
    r.add_argument("--sync", action="store_true",
                   help="sync first when a sync is due, before each suite (the queue does this); without it a run"
                        " refuses to start while a sync is due")
    r.add_argument("--keep-server", action="store_true",
                   help="leave the model server running after a clean run, for a next run with the same server "
                        "command (the queue does this; any other run stops it)")
    g = sp.add_parser("grade", help="grade samples that lack a grade at the current grader version")
    g.add_argument("-s", "--suite"); g.add_argument("-c", "--config")
    g.add_argument("--judge", action="store_true", help="also run Claude judge graders (costs money)")
    g.add_argument("--batch", action="store_true", help="judge via the Message Batches API (half price, slower)")
    g.add_argument("--batch-id", help="collect an earlier judge batch")
    g.add_argument("--judge-model"); g.add_argument("--judge-effort"); g.add_argument("--concurrency", type=int)
    g.add_argument("--dry-run", action="store_true", help="show what would be judged and stop")
    rg = sp.add_parser("regrade", help="run a grader again at its current version; a result that differs is recorded"
                       " as a correction of the grade (grade_override)")
    rg.add_argument("--grader", required=True, choices=[*graders.REGISTRY, graders.judge.NAME])
    rg.add_argument("--reason", required=True, help="why the answers are graded again")
    rg.add_argument("--by", help="who regrades (default: your user name)")
    rg.add_argument("-s", "--suite"); rg.add_argument("-c", "--config")
    rg.add_argument("--judge-model"); rg.add_argument("--judge-effort")
    ov = sp.add_parser("override", help="correct one answer's grade, with a reason; the grade stays and the correction"
                       " counts instead (grade_override)")
    ov.add_argument("sample_id", type=int)
    ov.add_argument("--score", type=float, required=True, help="the corrected score, 0..1")
    ov.add_argument("--passed", choices=["yes", "no"],
                    help="the corrected verdict; needed for graders that pass by their verdict (judges, imported)")
    ov.add_argument("--reason", required=True)
    ov.add_argument("--grader", help="the grader name whose latest grade is corrected (default: the grade the answer"
                    " is scored by)")
    ov.add_argument("--by", help="who makes the correction (default: your user name)")
    h = sp.add_parser("human", help="grade samples by hand"); h.add_argument("-s", "--suite")
    h.add_argument("--task")
    rp = sp.add_parser("report"); rp.add_argument("-s", "--suite", required=True)
    rp.add_argument("-c", "--config", action="append"); rp.add_argument("--by", choices=["label", "task", "category", "suite"])
    rp.add_argument("--all-versions", action="store_true")
    jd = sp.add_parser("judge", help="LLM judging through a Claude Code session (no API key)")
    jd.add_argument("action", choices=["status", "export", "preview", "import"]); jd.add_argument("batch", nargs="?")
    jd.add_argument("-s", "--suite"); jd.add_argument("-c", "--config"); jd.add_argument("--limit", type=int)
    jd.add_argument("--model", default=graders.cc_judge.DEFAULT_MODEL, help="the model doing the grading in Claude Code")
    jd.add_argument("--regrade", action="store_true",
                    help="also export answers judged only by an older version (older rules, or before judge_cc)")
    jd.add_argument("--fix", action="store_true", help="import as corrections (grade_override) of grades already"
                    " imported; only lines that differ from the answer's grade as it stands are recorded")
    jd.add_argument("--reason", help="with --fix: why the judgements are corrected")
    co = sp.add_parser("corrections", help="list grade corrections (grade_override); read-only")
    co.add_argument("--stranded", action="store_true",
                    help="only those that no longer count because their grade was replaced, to carry forward by hand")
    sh = sp.add_parser("show"); sh.add_argument("sample_id", type=int)
    ex = sp.add_parser("explore", help="exploration study: the fastest way to run a model locally (explore/*.yaml)")
    ex.add_argument("study", nargs="?"); ex.add_argument("--report", action="store_true")
    ex.add_argument("--json", action="store_true", help="with --report: the summary as JSON")
    ex.add_argument("--run", type=int, help="with --report or --adopt: this exploration run instead of the newest")
    ex.add_argument("--rounds", type=int); ex.add_argument("--only", nargs="+", help="groups or group/candidate")
    ex.add_argument("--new", action="store_true", help="start a new exploration run instead of continuing one")
    ex.add_argument("--dry-run", action="store_true", help="show the candidates; changes nothing")
    ex.add_argument("--survey", action="store_true",
                    help="planned study: survey the GPU and model files and show the plan, then stop (stops a kept"
                         " server and runs llama-fit-params: use it when the GPU is free); writes nothing")
    ex.add_argument("--notes")
    ex.add_argument("--quality", action="store_true",
                    help="measure the quality check (next-token distributions) for candidates of a run that lack it")
    ex.add_argument("--adopt", metavar="GROUP",
                    help="show the config change of the group's pick, with its evidence; changes nothing without --write")
    ex.add_argument("--write", action="store_true",
                    help="with --adopt: apply the change to configs/<base>.yaml (a new config version: its earlier"
                         " answers go out of date); refused while the file has uncommitted changes")
    bu = sp.add_parser("builds", help="another build of an engine that counts as a config version's setup"
                       " (evalkit/builds.py)")
    bs = bu.add_subparsers(dest="action", required=True)
    ba = bs.add_parser("accept", help="accept the builds a study showed to give the same predictions: their configs"
                       " keep their versions and answers; starts no server")
    ba.add_argument("study"); ba.add_argument("--run", type=int, help="this exploration run instead of the newest")
    ba.add_argument("--dry-run", action="store_true", help="show the verdicts and what would be accepted; changes nothing")
    bs.add_parser("list", help="the builds accepted so far; read-only")
    qu = sp.add_parser("queue", help="the run queue: every real run goes through it (evalkit/runqueue.py)")
    qs = qu.add_subparsers(dest="action", required=True)
    qa = qs.add_parser("add", help="queue a suite on a config (-s, -c) or a study (-e)")
    qa.add_argument("-s", "--suite"); qa.add_argument("-c", "--config")
    qa.add_argument("-e", "--explore", help="queue a study (explore/<name>.yaml) instead of a suite")
    qa.add_argument("--reps", type=int); qa.add_argument("--notes"); qa.add_argument("--front", action="store_true")
    ql = qs.add_parser("list", help="the items, the worker and who holds the GPU")
    ql.add_argument("--json", action="store_true",
                    help="print it as one JSON object, for programs (runqueue.status: items, paused = on hold,"
                         " worker, worker_needed, gpu); reads only")
    qs.add_parser("work", help="be the worker: run the waiting items one at a time, stop when none is left")
    qs.add_parser("start", help="start a worker if there is work and none runs (the queue starts its own; this is"
                  " for after a reboot or a crash)")
    qs.add_parser("hold", help="the running item stops at its next boundary; nothing new starts")
    qs.add_parser("stop", help="hold, and pause the running item now (its answers are kept)")
    qs.add_parser("release", help="end the hold")
    qs.add_parser("clear", help="take the finished items off the list")
    qs.add_parser("regroup", help="put waiting items that need the same model server next to each other")
    for c, h in (("pause", "hold one item (a running one is stopped and keeps its answers)"),
                 ("resume", "put a paused or interrupted item back in line"), ("cancel", "stop an item for good"),
                 ("retry", "queue an item again"), ("remove", "take an item that is not running off the list")):
        qs.add_parser(c, help=h).add_argument("id", type=int)
    mv = qs.add_parser("move", help="move a waiting item up (-1) or down (+1) among the waiting items")
    mv.add_argument("id", type=int); mv.add_argument("step", type=int, choices=[-1, 1])
    sp.add_parser("structured", help="answer-format enforcement: state of every answer, stale answers and rerun cost"
                  " (read-only; `evalkit sync` refreshes the states)")
    ui = sp.add_parser("ui", help="browse the database with Datasette (read-only) on 127.0.0.1")
    ui.add_argument("--port", type=int, default=8001)
    a = p.parse_args(argv)
    try:
        command(a)
    except (db.SchemaMismatch, sync.SyncDue, migrations.UnfinishedRuns, migrations.QueueBusy,
            migrations.QueueFileUnreadable, runqueue.LeaseLost, runqueue.StopAsked, catalog.Retired,
            specs.SpecError, graders.OverrideError, runqueue.GpuBusy, configs.CannotRun) as e:
        sys.exit(f"evalkit {a.cmd}: {e}")


def command(a):
    R = root()
    if a.cmd == "migrate":
        if a.status:
            st = migrations.status(db_path())
            print(f"schema {st['version']}, this code: {st['latest']}; pending: "
                  + (", ".join(f"{v} ({t})" if v else t for v, t in st["pending"]) or "nothing"))
            return
        con = db.open_raw(db_path())
        done = migrations.migrate(con)
        print(f"schema {db.schema_version(con)}" + ("" if done else ": nothing to migrate"))
    elif a.cmd == "sync":
        sync.run(con_(write=True), R, force=a.force)
    elif a.cmd == "lint":
        from . import lint
        errs = lint.check(R)
        print("\n".join(errs) or "names ok")
        sys.exit(1 if errs else 0)
    elif a.cmd == "list":
        if a.what == "tasks":
            ts = tasks.index(R)
            if a.suite:
                ids = {t for p in suites.parts(a.suite, suites.load_all(R), ts) for t in p["task_ids"]}
                ts = [t for t in ts if t["task_id"] in ids]
            for t in ts:
                gr = t["spec"]["grader"]
                gr = "+".join(x["type"] for x in (gr if isinstance(gr, list) else [gr]))
                print(f"{t['task_id']:28} {t['difficulty'] or '':7} {gr:16} {','.join(t['labels'])}")
        elif a.what == "suites":
            ts = tasks.index(R)
            defs = suites.load_all(R)
            for name, s in sorted(defs.items(), key=lambda x: (suites.is_collection(x[0], defs), x[0])):
                if suites.is_collection(name, defs):
                    ps = suites.parts(name, defs, ts)
                    n = len({t for p in ps for t in p["task_ids"]})
                    print(f"{name:24} collection, {n:3} tasks: {' + '.join(p['name'] for p in ps)}  {s.get('description', '')}")
                    continue
                rs = suites.resolve(name, defs, ts)
                print(f"{name:24} {len(rs['task_ids']):3} tasks x {rs['reps']} reps  params {rs['params_hash']}  "
                      f"{s.get('description', '')}")
        elif a.what == "configs":
            models = configs.load_models(R)
            for name, c in sorted(configs.load_all(R).items(),
                                  key=lambda kv: (kv[1]["status"] == "archived", (kv[1].get("info") or {}).get("model") or "", kv[0])):
                print(f"{configs.display_name(c, models):40} {c['status']:9} {name}")
        else:
            con = con_()
            for x in con.execute("SELECT r.id, r.suite, r.collection, c.name, r.status, datetime(r.started_at,'unixepoch','localtime') t,"
                                 " (SELECT COUNT(*) FROM sample WHERE run_id=r.id) n FROM run r JOIN config_version cv ON cv.id=r.config_version_id JOIN config c ON c.id=cv.config_id"
                                 " ORDER BY r.id DESC LIMIT 30"):
                print(f"{x['id']:4} {x['t']} {x['suite'] + (' (' + x['collection'] + ')' if x['collection'] else ''):30} {x['name']:24} {x['status']:11} {x['n']} samples")
    elif a.cmd == "queue":
        queue_command(a)
    elif a.cmd == "builds":
        builds_command(a, R)
    elif a.cmd == "structured":
        from . import structured
        structured.status(con_(), R)
    elif a.cmd == "run":
        con = con_(write=not a.dry_run)
        catalog.refuse_retired(con, R, suite=a.suite, config=a.config)
        defs = suites.load_all(R)
        coll = a.suite if suites.is_collection(a.suite, defs) else None
        ms = suites.members(a.suite, defs)   # a plain suite is its own only member
        item = runqueue.queue_item_env()      # set by the queue worker for its item's process
        with contextlib.ExitStack() as held:
            # the whole command holds the GPU (a collection's suites share one server); a dry run needs none
            lease = None if a.dry_run else held.enter_context(runqueue.gpu_lease(db_path(), "run", item))
            try:
                for i, m in enumerate(ms):
                    if i and item is not None and not a.dry_run and runqueue.on_hold(db_path()):
                        # the queue was put on hold: stop between suites; the worker puts this item back in line,
                        # and its next run reuses the answers so far and continues with this suite
                        print(f"queue on hold: stopping before {m}", flush=True)
                        sys.exit(runqueue.HELD_RC)
                    if coll:
                        print(f"--- collection {coll}: {m}", flush=True)
                    if a.sync and not a.dry_run:
                        sync.run(con, R)
                    # the members of a collection share one model server: it is loaded once, not once per suite
                    runner.run(con, R, m, a.config, reps=a.reps, dry_run=a.dry_run, notes=a.notes,
                               auto_grade=not a.no_grade, collection=coll, keep=a.keep_server or i < len(ms) - 1,
                               lease=lease)
            except runner.ServerDown as e:
                print(f"stopped: {e}", flush=True)
                sys.exit(3)
            finally:
                if not a.keep_server and not a.dry_run:
                    runner.stop_kept(R / "data")
        if not a.dry_run:
            report.report(con, suites.parts(a.suite, defs, tasks.index(R)), [a.config], title=coll)
    elif a.cmd in ("grade", "regrade"):
        con = con_(write=not (a.cmd == "grade" and a.dry_run))
        ids = suite_samples(con, a.suite, a.config) if a.suite else all_samples(con)
        jo = {"model": a.judge_model, "effort": a.judge_effort, "concurrency": getattr(a, "concurrency", None)}
        if a.cmd == "regrade":
            new, fixed, same, conflicts = graders.regrade(con, ids, a.grader, a.reason, a.by or getpass.getuser(), jo)
            print(f"{a.grader}: {new} new grades, {fixed} corrections, {same} unchanged"
                  + (f", {conflicts} corrected grades left as they are" if conflicts else ""))
            return
        if a.batch_id:
            from .graders import judge as J
            _, client = J._client()
            todo = graders.pending(con, ids, J.NAME, jo)
            reqs = {sid: (None, ver) for sid, _, ver, _ in todo}
            J.collect_batch(con, client, a.batch_id, reqs, J.opts(jo), graders._record_grade)
            return
        if a.dry_run:
            todo = graders.pending(con, ids, graders.judge.NAME, jo)
            print(f"{len(ids)} samples in scope; judge would grade {len(todo)} (model {jo['model'] or 'default'})")
            return
        graders.grade_many(con, ids, judge=a.judge, batch=a.batch, judge_opts=jo)
    elif a.cmd == "override":
        con = con_(write=True)
        i = graders.override(con, a.sample_id, a.score, None if a.passed is None else a.passed == "yes", a.reason,
                             a.by, a.grader)
        print(f"correction {i} recorded for answer {a.sample_id}")
    elif a.cmd == "human":
        con = con_(write=True)
        ids = suite_samples(con, a.suite) if a.suite else all_samples(con)
        for sid in ids:
            s, tv = graders._load(con, sid)
            if a.task and tv["task_id"] != a.task:
                continue
            if not any(g["type"] == "human" for g in graders.specs_of(tv, s)):
                continue
            if con.execute("SELECT 1 FROM grade WHERE sample_id=? AND grader='human'", (sid,)).fetchone():
                continue
            print("=" * 80, f"\nsample {sid}  task {tv['task_id']} v{tv['version']} rep {s['rep']}\n", "-" * 80)
            print(tv["prompt"], "\n", "-" * 80)
            print(s["content"], "\n", "-" * 80)
            ans = input("score 0..1 (Enter = skip, q = quit) > ").strip()
            if ans == "q":
                break
            if ans:
                graders.store_human(con, sid, float(ans), input("note > ").strip() or None)
    elif a.cmd == "report":
        con = con_()
        defs = suites.load_all(R)
        report.report(con, suites.parts(a.suite, defs, tasks.index(R)), a.config, a.by, a.all_versions,
                      title=a.suite if suites.is_collection(a.suite, defs) else None)
    elif a.cmd == "ui":
        con_().close()   # the database is at this code's schema (Datasette opens the file itself)
        print(f"Datasette on http://127.0.0.1:{a.port}  (from another machine: ssh -L {a.port}:127.0.0.1:{a.port} desktop)")
        argv = datasette_argv(R / "data" / "evalkit.sqlite", a.port)
        os.execv(argv[0], argv)
    elif a.cmd == "judge":
        from .graders import cc_judge as CC
        if a.action == "preview":
            if not a.batch:
                sys.exit("judge preview needs the batch folder")
            CC.preview(Path(a.batch)); return
        con = con_(write=a.action == "import")
        if a.action == "import":
            if not a.batch:
                sys.exit(f"judge {a.action} needs the batch folder")
            n, same, errs = CC.import_(con, Path(a.batch), a.model, R, fix=a.fix, reason=a.reason)
            print(f"imported {n} {'corrections' if a.fix else 'grades'}"
                  + (f", {same} {'unchanged left as they are' if a.fix else 'already imported, skipped'}" if same else "")
                  + (f"; {len(errs)} errors:\n  " + "\n  ".join(errs) if errs else ""))
            return
        ids = suite_samples(con, a.suite, a.config) if a.suite else all_samples(con)
        todo = graders.judge_waiting(con, R, ids, a.model)
        if a.action == "status":
            by = {}
            for sid, _, _, state in todo:
                t = graders._load(con, sid)[1]["task_id"]
                by.setdefault(state, {}).setdefault(t, 0)
                by[state][t] += 1
            print(f"judging rules {CC.rules_version(R)} (judging/RULES.md)")
            for state, label in (("new", "never judged"),
                                 ("out_of_date", "judged only by an older version (export --regrade)")):
                b = by.get(state, {})
                print(f"{sum(b.values())} answers {label}" + (": " + ", ".join(f"{k} {v}" for k, v in sorted(b.items())) if b else ""))
            st = graders.stranded_corrections(con)
            if st:
                print(f"{len(st)} correction{' no longer counts' if len(st) == 1 else 's no longer count'}: their grade"
                      " was replaced (evalkit corrections --stranded)")
        else:
            if not a.regrade:
                todo = [t for t in todo if t[3] == "new"]
            if not todo:
                print("nothing to judge"); return
            d = CC.export(con, todo, graders._load, R / "data" / "judge", a.model, R, a.limit)
            print(f"{min(len(todo), a.limit or len(todo))} items -> {d}/items.md")
    elif a.cmd == "explore":
        from . import explore
        if not a.study:
            for n, s in explore.load_all(R).items():
                print(f"{n:28} {' '.join(str(s.get('description', '')).split())[:110]}")
            return
        if a.write and not a.adopt:
            sys.exit("--write goes with --adopt GROUP")
        if a.adopt:
            from . import adopt
            try:   # the database is only read: --write changes the config file
                adopt.adopt(con_(), R, a.study, a.adopt, a.run, write=a.write)
            except adopt.Refused as e:
                sys.exit(f"refused: {e}")
            return
        con = con_(write=not (a.report or a.dry_run or a.survey))
        if a.report:
            explore.report(con, a.study, a.run, a.json, root=R)
            return
        if a.quality:
            explore.report(con, a.study, explore.quality(con, R, a.study, a.run), root=R)
            return
        explore.run(con, R, a.study, rounds=a.rounds, only=a.only, new=a.new, dry_run=a.dry_run or a.survey,
                    survey=a.survey, notes=a.notes)
        if not (a.dry_run or a.survey):
            explore.report(con, a.study, root=R)
    elif a.cmd == "corrections":
        con = con_()
        if a.stranded:
            for r in graders.stranded_corrections(con):
                print(f"answer {r['sample_id']}: correction {r['id']} of {r['grader']} {r['grader_version']} by"
                      f" {r['made_by']} (score {r['score']}, passed {r['passed']}: {r['reason']}) no longer counts;"
                      f" now {r['now_grader']} {r['now_version']} (grade {r['now_grade_id']})")
            return
        for r in con.execute("SELECT o.*, g.sample_id, g.grader, g.grader_version FROM grade_override o"
                             " JOIN grade g ON g.id = o.grade_id ORDER BY o.id"):
            print(f"{r['id']:5} answer {r['sample_id']} {r['grader']} {r['grader_version']}: score {r['score']} passed"
                  f" {r['passed']} by {r['made_by']}" + (f" (carried from {r['carried_from']})" if r["carried_from"] else "")
                  + f"  {r['reason']}")
    elif a.cmd == "show":
        con = con_()
        s, tv = graders._load(con, a.sample_id)
        print(f"task {tv['task_id']} v{tv['version']}  rep {s['rep']}  status {s['status']}  {s['gen_tokens']} tok "
              f"{s['gen_tps']} tok/s")
        print("--- prompt ---\n" + tv["prompt"])
        if s["reasoning"]:
            print("--- reasoning ---\n" + s["reasoning"][:4000])
        state = [f"{k}: {s[k]}" for k in ("error_kind", "superseded_by", "invalid_code", "invalid_note")
                 if s[k] is not None]
        if state:
            print("  ".join(state))
        print("--- answer ---\n" + (s["content"] or ""))
        if s["error_detail"]:
            print("--- error ---\n" + s["error_detail"])
        print("--- grades ---")
        for g in con.execute("SELECT * FROM grade WHERE sample_id=? ORDER BY created_at", (a.sample_id,)):
            print(f"{g['grader']:12} {g['grader_version']:24} score={g['score']} passed={g['passed']} "
                  f"{(g['details'] or '')[:300]}")
            for o in con.execute("SELECT * FROM grade_override WHERE grade_id=? ORDER BY created_at, id", (g["id"],)):
                print(f"  corrected by {o['made_by']}: score={o['score']} passed={o['passed']}  {o['reason']}")


if __name__ == "__main__":
    sys.exit(main())
