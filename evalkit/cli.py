"""evalkit command line. Run from the repo root (or set EVALKIT_ROOT).

Each command opens the database the way it needs it: commands that only read open it read-only and change nothing;
no command migrates or syncs as a side effect (`evalkit migrate`, `evalkit sync`)."""
import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

from . import (backup, catalog, configs, db, graders, migrations, paths, poweroff, report, runner, runqueue, specs, suites,
               sync, tasks, views)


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
    paused = "; the queue is paused" if q["paused"] else ""
    if rq.worker_alive(q):
        return f"worker: running, {q['worker'].get('status', '')}{paused}"
    if q["worker_needed"]:
        return f"worker: not running, though there is work for one: start it with `evalkit queue start`{paused}"
    if q["paused"]:
        return "worker: none; the queue is paused: nothing starts until `evalkit queue resume`"
    return "worker: none; one starts by itself when a run is queued"


def _pause_line(x):
    """A pause in `evalkit queue list`, from runqueue.read()."""
    off = x.get("poweroff")
    return "pause the queue" + (", then power off" if off else "") + (
        f" (a reboot ended its authorization: `evalkit queue poweroff {x['id']}`)" if off == "expired" else "")


def queue_command(a):
    """`evalkit queue ACTION`: the run queue (evalkit/runqueue.py)."""
    from . import runqueue as rq
    act = a.action
    if act == "add":
        if a.pause and (a.suite or a.config or a.explore or a.parallel or a.reps):
            sys.exit("evalkit queue add: --pause goes with --after, --front, --poweroff and --notes only")
        if not a.pause and (a.after is not None or a.poweroff):
            sys.exit("evalkit queue add: --after and --poweroff are for a pause (--pause)")
        if a.pause:
            print(rq.add_pause(a.notes, a.front, a.after, a.poweroff))
        elif a.explore:
            print(rq.add_explore(a.explore, a.notes, a.front))
        elif a.parallel:
            print(rq.add_parallel(a.parallel, a.notes, a.front))
        elif a.suite and a.config:
            print(rq.add(a.suite, a.config, a.reps, a.notes, a.front))
        else:
            sys.exit("evalkit queue add: needs -s SUITE and -c CONFIG, -e STUDY, -p TEST, or --pause")
        if rq.is_paused():
            print("the queue is paused: nothing starts until `evalkit queue resume`")
    elif act == "list" and a.json:
        print(json.dumps(rq.status()))
    elif act == "list":
        q = rq.read()
        print(_worker_line(rq, q))
        g = rq.holder("gpu")
        if g:
            print(f"GPU: {rq.describe(g)}")
        for x in q["items"]:
            what = (_pause_line(x) if x.get("kind") == "pause" else
                    f"study {x['study']}" if x.get("kind") == "explore" else
                    f"parallel test {x['parallel']}" if x.get("kind") == "parallel" else f"{x['suite']:<26} {x['config']}")
            print(f"#{x['id']:<4} {x['state']:<11} {what}")
    elif act == "work":
        if rq.work() == rq.RESTART:   # the code changed: go on as the new code
            sys.stdout.flush()
            sys.stderr.flush()
            os.execv(str(rq.EVALKIT), [str(rq.EVALKIT), "queue", "work"])
    elif act == "start":
        print(rq.start_worker())
    elif act in ("pause", "resume"):
        getattr(rq, act)()
    elif act == "stop":
        iid = rq.stop()
        print("queue paused; " + (f"item #{iid} is stopping and goes back in line" if iid else "nothing was running"))
    elif act == "move":
        rq.move(a.id, a.place)
    elif act == "requeue":
        rq.requeue(a.id)
    elif act == "retry":
        print(rq.retry(a.id))
    elif act == "poweroff":
        rq.authorize_poweroff(a.id)
        print(f"the machine powers off when the queue reaches pause #{a.id}; a reboot before that ends it")
    else:
        {"postpone": rq.postpone, "cancel": rq.cancel}[act](a.id)


def place(text):
    """A place in the queue, for argparse. A signed number is refused: it reads as a step up or down."""
    if not text.isdecimal():
        raise argparse.ArgumentTypeError(f"{text} is not a place: give a number from 1, without a sign")
    return int(text)


def main(argv=None):
    p = argparse.ArgumentParser(prog="evalkit")
    sp = p.add_subparsers(dest="cmd", required=True)
    mg = sp.add_parser("migrate", help="bring the database to the schema this code needs (numbered migrations)")
    mg.add_argument("--status", action="store_true", help="show the schema version and the pending steps; change nothing")
    sp.add_parser("backup",
                  help="copy the database and data/judge to the backup folder (site.local.toml), also during a run")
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
    g = sp.add_parser("grade", help="grade answers that lack a grade at the current grader version")
    g.add_argument("-s", "--suite"); g.add_argument("-c", "--config")
    g.add_argument("--dry-run", action="store_true", help="show what would be graded and stop")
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
    sa = sp.add_parser("set-aside", help="set aside the answers a config gave with one engine build shown to be wrong,"
                       " or in runs whose speed was distorted; they stay, stop counting and are run again")
    sa.add_argument("-c", "--config", required=True)
    which = sa.add_mutually_exclusive_group(required=True)
    which.add_argument("--build", help="the build's commit, at least 7 characters")
    which.add_argument("--run", type=int, action="append", metavar="ID", help="a run whose speed something outside the"
                       " config and its build distorted; repeat it for more runs")
    sa.add_argument("--reason", required=True, help="the evidence that the results are not accurate or representative")
    sa.add_argument("--dry-run", action="store_true", help="count the answers; changes nothing")
    ka = sp.add_parser("keep-answers", help="after a config's context changed and nothing else: keep the answers the old"
                       " context did not touch, because the speed is the same; the others run again")
    ka.add_argument("-c", "--config", required=True)
    ka.add_argument("--reason", required=True, help="the evidence that the config is as fast with its new context")
    ka.add_argument("--dry-run", action="store_true", help="count the answers; changes nothing")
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
    sp.add_parser("corrections", help="list grade corrections (grade_override); read-only")
    sh = sp.add_parser("show"); sh.add_argument("sample_id", type=int)
    ex = sp.add_parser("explore", help="study: the fastest way to run a model locally (explore/*.yaml)")
    ex.add_argument("study", nargs="?"); ex.add_argument("--report", action="store_true")
    ex.add_argument("--json", action="store_true", help="with --report: the summary as JSON")
    ex.add_argument("--run", type=int, help="with --report or --adopt: this study run instead of the newest")
    ex.add_argument("--rounds", type=int); ex.add_argument("--only", nargs="+", help="groups or group/candidate")
    ex.add_argument("--new", action="store_true", help="start a new study run instead of continuing one")
    ex.add_argument("--dry-run", action="store_true", help="show the candidates; changes nothing")
    ex.add_argument("--survey", action="store_true",
                    help="planned study: survey the GPU and model files and show the plan, then stop (stops a kept"
                         " server and runs llama-fit-params: use it when the GPU is free); writes nothing")
    ex.add_argument("--notes")
    ex.add_argument("--adopt", metavar="GROUP",
                    help="print the config change of the group's pick, with its evidence; edit the yaml by hand")
    pa = sp.add_parser("parallel", help="parallel test: how engines hold up with several requests at once"
                       " (parallel/*.yaml)")
    pa.add_argument("test", nargs="?"); pa.add_argument("--report", action="store_true", help="show the newest run")
    pa.add_argument("--json", action="store_true", help="with --report: the summary as JSON")
    pa.add_argument("--run", type=int, help="with --report: this run instead of the newest")
    pa.add_argument("--new", action="store_true", help="start a new run instead of continuing one that is not done")
    pa.add_argument("--dry-run", action="store_true", help="show what would run; changes nothing")
    pa.add_argument("--notes")
    qu = sp.add_parser("queue", help="the run queue: every real run goes through it (evalkit/runqueue.py)")
    qs = qu.add_subparsers(dest="action", required=True)
    qa = qs.add_parser("add", help="queue a suite on a config (-s, -c), a study (-e), a parallel test (-p) or a pause"
                       " (--pause)")
    qa.add_argument("-s", "--suite"); qa.add_argument("-c", "--config")
    qa.add_argument("-e", "--explore", help="queue a study (explore/<name>.yaml) instead of a suite")
    qa.add_argument("-p", "--parallel", help="queue a parallel test (parallel/<name>.yaml) instead of a suite")
    qa.add_argument("--reps", type=int); qa.add_argument("--notes"); qa.add_argument("--front", action="store_true")
    qa.add_argument("--pause", action="store_true", help="instead of a run: the queue pauses when it gets there")
    qa.add_argument("--after", type=int, metavar="ID", help="with --pause: right after this item (default: at the end)")
    qa.add_argument("--poweroff", action="store_true",
                    help="with --pause: then power the machine off; asks for your sudo password now")
    ql = qs.add_parser("list", help="the items, the worker and who holds the GPU")
    ql.add_argument("--json", action="store_true",
                    help="print it as one JSON object, for programs (runqueue.status: items, paused,"
                         " worker, worker_needed, gpu); reads only")
    qs.add_parser("work", help="be the worker: run the waiting items one at a time, stop when none is left")
    qs.add_parser("start", help="start a worker if there is work and none runs (the queue starts its own; this is"
                  " for after a reboot or a crash)")
    qs.add_parser("pause", help="pause the queue: nothing new starts; the running item finishes")
    qs.add_parser("stop", help="pause the queue and stop the running item now (it keeps its answers and"
                  " its place in line)")
    qs.add_parser("resume", help="the queue goes on after a pause or a stop")
    for c, h in (("postpone", "set one item aside until it is requeued (a running one is stopped and keeps its answers)"),
                 ("requeue", "put a postponed or interrupted item back in line"),
                 ("cancel", "stop an item for good, or take a finished one off the list"),
                 ("retry", "queue an item again; takes a failed or interrupted one off the list"),
                 ("poweroff", "power the machine off when the queue reaches this pause; asks for your sudo password now")):
        qs.add_parser(c, help=h).add_argument("id", type=int)
    mv = qs.add_parser("move", help="move a waiting item to a place among the waiting items (1 is next)")
    mv.add_argument("id", type=int); mv.add_argument("place", type=place, metavar="PLACE")
    ui = sp.add_parser("ui", help="browse the database with Datasette (read-only) on 127.0.0.1")
    ui.add_argument("--port", type=int, default=8001)
    dash = sp.add_parser("dashboard", help="the evalkit dashboard on 127.0.0.1 (site.toml dashboard port)")
    dash.add_argument("--port", type=int)
    a = p.parse_args(argv)
    try:
        command(a)
    except (db.SchemaMismatch, sync.SyncDue, migrations.UnfinishedRuns, migrations.OldSchema,
            runqueue.LeaseLost, runqueue.StopAsked, catalog.Retired,
            specs.SpecError, graders.OverrideError, db.SetAsideError, db.KeepError, runqueue.GpuBusy, configs.CannotRun,
            poweroff.NotAuthorized, backup.BackupError) as e:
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
    elif a.cmd == "backup":
        archive, gone = backup.run()
        print(f"{archive} ({archive.stat().st_size / 1e6:.1f} MB)" + (f"; deleted {', '.join(gone)}" if gone else ""))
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
                print(f"{x['id']:4} {x['t']} {x['suite'] + (' (' + x['collection'] + ')' if x['collection'] else ''):30} {x['name']:24} {x['status']:11} {x['n']} answers")
    elif a.cmd == "queue":
        queue_command(a)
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
                    if coll:
                        print(f"--- collection {coll}: {m}", flush=True)
                    if a.sync and not a.dry_run:
                        sync.run(con, R)
                    # the members of a collection share one model server: it is loaded once, not once per suite
                    runner.run(con, R, m, a.config, reps=a.reps, dry_run=a.dry_run, notes=a.notes,
                               auto_grade=not a.no_grade, collection=coll, keep=i < len(ms) - 1,
                               lease=lease)
            except runner.ServerDown as e:
                print(f"stopped: {e}", flush=True)
                sys.exit(3)
            finally:
                if not a.dry_run:
                    runner.stop_kept(R / "data")
        if not a.dry_run:
            report.report(con, suites.parts(a.suite, defs, tasks.index(R)), [a.config], title=coll)
    elif a.cmd == "grade":
        con = con_(write=not a.dry_run)
        ids = suite_samples(con, a.suite, a.config) if a.suite else all_samples(con)
        if a.dry_run:
            n = 0
            for sid in ids:
                s, tv = graders._load(con, sid)
                for gspec in graders.specs_of(tv, s):
                    t = gspec["type"]
                    if graders.KIND.get(t) != "automatic":
                        continue
                    if not graders._grade_id(con, sid, t, graders.version_of(t, gspec)):
                        n += 1
            print(f"{len(ids)} answers in scope; {n} automatic grades would be written")
            return
        graders.grade_many(con, ids)
    elif a.cmd == "override":
        con = con_(write=True)
        i = graders.override(con, a.sample_id, a.score, None if a.passed is None else a.passed == "yes", a.reason,
                             a.by, a.grader)
        print(f"correction {i} recorded for answer {a.sample_id}")
    elif a.cmd == "report":
        con = con_()
        defs = suites.load_all(R)
        report.report(con, suites.parts(a.suite, defs, tasks.index(R)), a.config, a.by, a.all_versions,
                      title=a.suite if suites.is_collection(a.suite, defs) else None)
    elif a.cmd == "dashboard":
        sys.path.insert(0, str(paths.CHECKOUT))
        from dashboard import server as dash
        dash.serve(a.port)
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
        if a.adopt:
            from . import adopt
            try:
                adopt.adopt(con_(), R, a.study, a.adopt, a.run)
            except adopt.Refused as e:
                sys.exit(f"refused: {e}")
            return
        con = con_(write=not (a.report or a.dry_run or a.survey))
        if a.report:
            explore.report(con, a.study, a.run, a.json, root=R)
            return
        explore.run(con, R, a.study, rounds=a.rounds, only=a.only, new=a.new, dry_run=a.dry_run or a.survey,
                    survey=a.survey, notes=a.notes)
        if not (a.dry_run or a.survey):
            explore.report(con, a.study, root=R)
    elif a.cmd == "parallel":
        from . import parallel
        if not a.test:
            for n, t in parallel.load_all(R).items():
                print(f"{n:28} {' '.join(t['description'].split())[:110]}")
            return
        con = con_(write=not (a.report or a.dry_run))
        run_id = a.run
        if not a.report:
            try:
                run_id = parallel.run(con, R, a.test, new=a.new, dry_run=a.dry_run, notes=a.notes)
            except runner.PortBusy as e:
                sys.exit(f"stopped: {e}; start it again to continue")
        if not a.dry_run:
            parallel.report(con, a.test, run_id, a.json)
    elif a.cmd == "set-aside":
        con = con_(write=not a.dry_run)
        if a.run:
            ids = db.set_aside_runs(con, a.config, a.run, a.reason, a.dry_run)
            which = f"in run {', '.join(map(str, a.run))}"
        else:
            ids = db.set_aside(con, a.config, a.build, a.reason, a.dry_run)
            which = f"with build {a.build}"
        print(f"{len(ids)} answers of {a.config} {which} {'would be ' if a.dry_run else ''}set aside")
    elif a.cmd == "keep-answers":
        con = con_(write=not a.dry_run)
        sync.require(con, R)
        spec = configs.resolve(con, configs.runnable(R, a.config), store=not a.dry_run)
        kept, again = db.keep_answers(con, a.config, spec, a.reason, a.dry_run)
        print(f"{a.config}: {len(kept)} answers {'would be ' if a.dry_run else ''}kept, {len(again)} run again")
    elif a.cmd == "corrections":
        con = con_()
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
        print("--- prompt ---\n" + tasks.asked(tv))
        if s["reasoning"]:
            print("--- reasoning ---\n" + s["reasoning"][:4000])
        state = [f"{k}: {s[k]}" for k in ("error_kind", "ended_by", "superseded_by", "invalid_code", "invalid_note")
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
