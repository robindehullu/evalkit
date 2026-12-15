"""evalkit lint: check every task, suite, config and study file against its schema (evalkit/specs.py), names against
NAMING.md, and that every question exists once and is used by a suite."""
import re
from pathlib import Path

from . import configs, explore, explore_plan, specs, suites, tasks

CATEGORIES = {"math", "reasoning", "coding", "instructions", "honesty", "vision", "writing", "knowledge", "agent",
              "hard_coding", "long_context"}
LABEL = re.compile(r"^[a-z]+(?:_[a-z]+)*$")   # a topic word; suites list their tasks, labels never name a suite
TASK_ID = re.compile(r"^([a-z_]+)\.([a-z0-9]+(?:_[a-z0-9.]+)*)$")
NAME = re.compile(r"^[a-z0-9]+(?:[-.][a-z0-9]+)*$")
HISTORY = re.compile(r"(^|[-_.])(round\d*|r\d+|legacy|new|old|final|tmp|test\d+|h2h\d*)($|[-_.])")


def check(root: Path) -> list[str]:
    errs = []
    all_tasks, defs = tasks.discover(root), suites.load_all(root)
    asked = {}
    for t in all_tasks:
        errs += specs.check_task(t["spec"], f"task {t['task_id']}")
        key = (t["prompt"].strip(), t["system"])
        if key in asked:
            errs.append(f"task {t['task_id']}: asks the same as {asked[key]}; a suite that needs it lists that task")
        asked.setdefault(key, t["task_id"])
        if t["spec"].get("answer_format") != "answer_line" and str(t["spec"].get("prompt", "")).endswith(tasks.ANSWER_SUFFIX):
            errs.append(f"task {t['task_id']}: write `answer_format: answer_line` instead of the ANSWER line in the prompt")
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
            errs.append(f"task {tid}: unknown category {cat} (add it to CATEGORIES in evalkit/lint.py)")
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
    errs, shown, models = [], {}, configs.load_models(root)
    try:
        cfgs = configs.load_all(root)
    except specs.SpecError as e:   # load_all checked every file against its schema; these are all the problems
        errs += str(e).splitlines()
        cfgs = None
    errs += _study_errors(root, cfgs)
    for name, c in (cfgs or {}).items():
        if c["status"] == "archived" and not isinstance(c.get("archived"), str):
            errs.append(f"config {name}: archived, needs an `archived:` note (why, and which config replaced it)")
        if "service" in c and not (isinstance(c["service"], str) and (c.get("endpoint") or {}).get("type") == "openai"):
            errs.append(f"config {name}: `service:` is the name of a systemd user service, for openai endpoints only")
        if c["status"] in ("preferred", "active"):   # one config per model variant on the leaderboards
            v = configs.display_name(c, models)
            if v in shown:
                errs.append(f"config {name}: {shown[v]} already shows as {v!r}: archive the one that is not the top"
                            " setup (configs/archive/, with a note), or set info.mode if they are different variations")
            shown[v] = name
        if not NAME.match(name) or HISTORY.search(name):
            errs.append(f"config {name}: lowercase words joined by '-', naming model, size, quant, variant")
    return errs


def _study_errors(root: Path, cfgs: dict | None) -> list[str]:
    """The option catalogue and every study. `cfgs` is None when a config file is broken: the groups' base configs
    are not checked then."""
    errs, cat = [], None
    if (root / "explore" / "options" / "llama-server.yaml").exists():
        cat = explore_plan.catalogue(root)
        errs = explore_plan.check_catalogue(cat)
        cat = None if errs else cat   # studies are checked against the options only when those are sound
    for name, study in explore.load_all(root).items():
        errs += explore_plan.check_study(study, cat, cfgs)
        if not NAME.match(name) or HISTORY.search(name):
            errs.append(f"study {name}: lowercase words joined by '-', naming the model and the question")
    return errs
