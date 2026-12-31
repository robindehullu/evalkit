"""evalkit lint: check every task, suite, config, study and parallel test file against its schema (evalkit/specs.py), names against
NAMING.md, and that every question exists once and is used by a suite."""
import re
from pathlib import Path

from . import catalog, configs, explore, parallel, specs, suites, support, tasks

CATEGORIES = catalog.CATEGORIES
LABEL = re.compile(r"^[a-z]+(?:_[a-z]+)*$")   # a topic word; suites list their tasks, labels never name a suite
TASK_ID = re.compile(r"^([a-z_]+)\.([a-z0-9]+(?:_[a-z0-9.]+)*)$")
NAME = re.compile(r"^[a-z0-9]+(?:[-.][a-z0-9]+)*$")
HISTORY = re.compile(r"(^|[-_.])(round\d*|r\d+|legacy|new|old|final|tmp|test\d+|h2h\d*)($|[-_.])")


def check(root: Path) -> list[str]:
    errs = []
    # unchecked loads: lint lists every problem below instead of stopping at the first broken file
    all_tasks, defs = tasks.discover(root, check=False), suites.load_all(root, check=False)
    asked = {}
    for t in all_tasks:
        errs += specs.check_task(t["spec"], f"task {t['task_id']}")
        key = (t["prompt"].strip(), t["system"], str(tasks.turns(t["spec"])))
        if key in asked:
            errs.append(f"task {t['task_id']}: asks the same as {asked[key]}; a suite that needs it lists that task")
        asked.setdefault(key, t["task_id"])
        if t["spec"].get("answer_format") != "answer_line" and str(t["spec"].get("prompt", "")).endswith(tasks.ANSWER_SUFFIX):
            errs.append(f"task {t['task_id']}: write `answer_format: answer_line` instead of the ANSWER line in the prompt")
        g = t["spec"].get("grader")
        if t["spec"].get("answer_format") != "python_block" and any(
                isinstance(x, dict) and x.get("type") == "python_tests" for x in (g if isinstance(g, list) else [g])):
            errs.append(f"task {t['task_id']}: a python_tests task needs `answer_format: python_block`, which tells the"
                        " model what the grader refuses")
        for lb in t["labels"]:
            if lb in defs or not LABEL.match(lb):
                errs.append(f"task {t['task_id']}: label {lb!r} should be a topic word (lowercase, '_' between words),"
                            " not a suite: suites list their tasks")
    used = set()
    for name in defs:
        if "collection" not in defs[name]:
            try:
                used |= set(suites.resolve(name, defs, all_tasks)["task_ids"])
            except ValueError as e:
                errs.append(str(e))
    for t in all_tasks:
        if t["task_id"] not in used:
            errs.append(f"task {t['task_id']}: no suite lists it")
    for t in all_tasks:
        tid, where = t["task_id"], t["path"]
        m = TASK_ID.match(tid)
        if not m:
            errs.append(f"task {tid}: id must be <category>.<subject> in lowercase ({where})")
            continue
        cat, subj = m.groups()
        if cat not in CATEGORIES:
            errs.append(f"task {tid}: unknown category {cat} (add it to CATEGORIES in evalkit/catalog.py)")
        if where != f"tasks/{cat}/{subj}":
            errs.append(f"task {tid}: folder should be tasks/{cat}/{subj}, is {where}")
        if HISTORY.search(subj):
            errs.append(f"task {tid}: subject names history, not content")
        if not t["title"] or HISTORY.search(t["title"].lower().replace(" ", "-")):
            errs.append(f"task {tid}: needs a descriptive title")
        if cat not in t["labels"]:
            errs.append(f"task {tid}: labels should include its category {cat}")
    for name, s in defs.items():
        schema_errs = specs.check_suite(s, f"suite {name}")
        errs += schema_errs
        if "collection" in s and not schema_errs:
            bad = [m for m in s["collection"] if m not in defs]
            if bad:
                errs.append(f"collection {name}: unknown members {bad}")
            else:
                try:
                    suites.members(name, defs)
                except ValueError as e:
                    errs.append(str(e))
        if not NAME.match(name) or HISTORY.search(name):
            errs.append(f"suite {name}: lowercase words joined by '-', naming the content")
    errs += _config_and_study_errors(root)
    return errs


def _config_and_study_errors(root: Path) -> list[str]:
    errs, shown, models = [], {}, {}
    try:
        models = configs.load_models(root)
    except specs.SpecError as e:
        errs += str(e).splitlines()
    try:
        cfgs = configs.load_all(root)
    except specs.SpecError as e:   # load_all checked every file against its schema; these are all the problems
        errs += str(e).splitlines()
        cfgs = None
    errs += _study_errors(root, cfgs)
    errs += _parallel_errors(root, cfgs)
    for name, c in (cfgs or {}).items():
        if c["status"] == "archived" and not isinstance(c.get("archived"), str):
            errs.append(f"config {name}: archived, needs an `archived:` note (why, and which config replaced it)")
        if c["status"] in ("preferred", "active"):
            # the setups compared with each other: those of a model variant that ask for the same effort
            thinks = support.thinks(c, models)
            made = c.get("effort") if thinks and c.get("effort_of") else None
            shown.setdefault((*configs.variant(c, models), thinks, made), []).append(name)
        if not NAME.match(name) or HISTORY.search(name):
            errs.append(f"config {name}: lowercase words joined by '-', naming model, size, quant, variant")
    # of the setups of those weights still being compared (other engines, other options), with thinking and without,
    # one is preferred
    for (v, *_), names in shown.items():
        top = [n for n in names if cfgs[n]["status"] == "preferred"]
        if len(names) > 1 and len(top) != 1:
            errs.append(f"configs {', '.join(names)} all show as {v!r}: mark exactly one `preferred:` (with the"
                        " evidence), archive the setups it beat (configs/archive/, with a note), or set info.mode if"
                        " they are different variations (another number of loops), never for an engine")
    # the leaderboards compare models at their best, so archiving never takes a model's last config
    in_use = {}
    for c in (cfgs or {}).values():
        if (model := (c.get("info") or {}).get("model")) and c["status"] != "test":
            in_use[model] = in_use.get(model, False) or c["status"] != "archived"
    errs += [f"model {m}: no config in use, every one is archived; keep its best one in configs/"
             for m, used in in_use.items() if not used]
    return errs


def _study_errors(root: Path, cfgs: dict | None) -> list[str]:
    """The option catalogue and every study. `cfgs` is None when a config file is broken: the groups' base configs
    are not checked then."""
    studies = explore.load_all(root, check=False)
    errs = explore.spec_errors(root, studies, cfgs)
    for name in studies:
        if not NAME.match(name) or HISTORY.search(name):
            errs.append(f"study {name}: lowercase words joined by '-', naming the model and the question")
    return errs


def _parallel_errors(root: Path, cfgs: dict | None) -> list[str]:
    """Every parallel test. `cfgs` as for the studies."""
    errs = []
    for name, t in parallel.load_all(root, check=False).items():
        errs += specs.check_parallel(t, cfgs, f"parallel test {name}", name)
        if not NAME.match(name) or HISTORY.search(name):
            errs.append(f"parallel test {name}: lowercase words joined by '-', naming the model and the question")
    return errs
