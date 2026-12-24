"""Judge through a Claude Code session instead of the API (no key needed), following the evalkit-judge skill.
Its grades are stored as grader judge_cc.

  evalkit judge status                          what waits: never judged, and judged only by an older version
  evalkit judge export [-s SUITE] [-c CONFIG] [--regrade] [--limit N]
                                                -> data/judge/<batch>/items.md + key.json + grades.jsonl
  (Claude grades the items in the session by judging/RULES.md, one JSON object per line in grades.jsonl)
  evalkit judge import data/judge/<batch> --model claude-opus-5-5
  evalkit judge import data/judge/<batch> --fix --reason "..."
                                                after correcting lines in grades.jsonl: records a correction
                                                (grade_override) only for the lines whose judgement differs from the
                                                answer's grade as it stands

The rules the judge reads to judge live in judging/RULES.md; judging/SKILL.md (installed as the Claude Code skill
evalkit-judge) says how to run a batch and points to them. The version of a judgement, judge_cc@<hash8>, hashes the
rules, how a batch shows each answer (HEADER, GROUP, HEAD, ITEM), how the score is computed (score_of), the task's
judge spec and the judge model; neither SKILL.md nor the API judge's prompt is part of it. Changing the rules makes
every earlier judgement out of date (export --regrade grades them again).

The judge only decides, per rubric item, met / partial / not met, and lists minor issues. evalkit computes score
and passed from that with one formula (score_of), so the same judgements always give the same score.

Blind: items carry no model or config name; answers to one task are grouped and shuffled; key.json maps
item -> sample (the grader never opens it).
"""
import hashlib
import json
import random
import re
import time
from pathlib import Path

from .. import db, tasks
from .judge import inputs
from .version import code

NAME = "judge_cc"   # the grader name its grades are stored under (graders.GRADES_AS)
DEFAULT_MODEL = "claude-opus-5-5"   # the model judging in Claude Code, unless --model says otherwise
MINOR_STEP, MINOR_MAX = 0.05, 3
# What the judge sees of a batch (items.md): its header, then per task a group (GROUP, with HEAD) and its answers
# (ITEM). All of it is part of a judgement's version.
HEADER = """# Judge batch {name}: {n} items in {groups} groups

Grade following the evalkit judging rules, {rules} (judging/RULES.md). Judge model: {model} via Claude Code.
Write one JSON object per item to grades.jsonl in this folder:
`{{"item": N, "criteria": [{{"item": 1, "met": true|"partial"|false, "note": "..."}}, ...], "minor": ["..."], \
"summary": "..."}}`

Do not open key.json.
"""
GROUP = "\n\n## Group {g}: {count} answers to one task\n\nRubric items {items}, pass bar {bar}.\n\n{head}\n"
HEAD = """<task>
{task}
</task>
{reference}<rubric>
{rubric}
</rubric>
{reasoning}"""
ITEM = "\n### Item {n} (group {g}, {words} words)\n\n<answer>\n{answer}\n</answer>\n"
KEY_FORMAT = 2   # key.json: 2 = judge_cc versions; batches without it were exported before them


def rules_path(root: Path) -> Path:
    """The rules the judge reads to judge. judging/SKILL.md, the skill that runs a batch, points to them; it is not
    part of a judgement's version."""
    return root / "judging" / "RULES.md"


def rules_version(root: Path) -> str:
    return "rules-" + hashlib.sha256(rules_path(root).read_bytes()).hexdigest()[:8]


def version(gspec: dict, model: str, root: Path) -> str:
    """judge_cc@<hash8>: the rules, how a batch shows an answer (header_text, group_text, item_head, item_text), how
    the score is computed (score_of), the task's judge spec and the judge model."""
    shown = code(header_text, group_text, item_head, item_text, score_of)
    return f"{NAME}@{db.sha([rules_path(root).read_text(), shown, gspec, model])[:8]}"


def header_text(name: str, n: int, groups: int, rules: str, model: str) -> str:
    return HEADER.format(name=name, n=n, groups=groups, rules=rules, model=model)


def group_text(g: int, count: int, gspec: dict, head: str) -> str:
    items, bar = rubric_items(gspec.get("rubric", ""))
    return GROUP.format(g=g, count=count, items=items, bar=sorted(bar), head=head)


def item_head(sample, tv, gspec) -> str:
    """The task, reference, rubric (and reasoning, when the spec asks for it) shown once above a group's answers."""
    return HEAD.format(**inputs(sample, tv, gspec)).rstrip()


def rubric_items(rubric: str) -> tuple[list[int], set[int]]:
    """Numbered rubric items and the pass-bar items (all items when the rubric names no pass bar)."""
    items = [int(m) for m in re.findall(r"(?m)^\s*(\d+)\.", rubric or "")]
    m = re.search(r"Pass bar:([^\n]*)", rubric or "")
    bar = {int(x) for x in re.findall(r"\d+", m.group(1))} if m else set(items)
    return items, bar & set(items) if items else bar


def credit(met) -> float:
    return {True: 1.0, "partial": 0.5, False: 0.0}[met]


def score_of(gspec: dict, criteria: list, minor: list) -> tuple[float, bool]:
    """passed: every pass-bar item fully met. score: 0.6-1.0 when passed (by the other items), 0-0.5 when not;
    minus 0.05 per minor issue (at most 3), never leaving its band."""
    items, bar = rubric_items(gspec.get("rubric", ""))
    c = {int(x["item"]): credit(x["met"]) for x in criteria}
    passed = all(c[i] == 1.0 for i in bar)
    pen = MINOR_STEP * min(len(minor), MINOR_MAX)
    if passed:
        rest = [i for i in items if i not in bar]
        s = 0.6 + 0.4 * (sum(c[i] for i in rest) / len(rest) if rest else 1.0) - pen
        return round(max(0.6, s), 3), True
    s = 0.5 * sum(c.values()) / len(items) - pen
    return round(max(0.0, s), 3), False


def words(text: str) -> int:
    return len(re.findall(r"\S+", text or ""))


def item_text(n: int, g: int, content) -> str:
    return ITEM.format(n=n, g=g, words=words(content), answer=content or "(empty answer)")


def export(con, todo, load, outroot: Path, model: str, root: Path, limit=None) -> Path:
    rnd = random.Random(time.time_ns())
    todo = list(todo)
    rnd.shuffle(todo)
    if limit:
        todo = todo[:limit]
    groups = {}
    for t in todo:
        groups.setdefault(load(con, t[0])[1]["task_id"], []).append(t)
    stamp, n = time.strftime("%Y%m%d-%H%M%S"), 1
    d = outroot / stamp
    while d.exists():   # two exports in one second
        n += 1
        d = outroot / f"{stamp}-{n}"
    d.mkdir(parents=True)
    rv = rules_version(root)
    key, parts, n = {}, [], 0
    for g, (task_id, ts) in enumerate(groups.items(), 1):
        s0, tv0 = load(con, ts[0][0])
        gspec = ts[0][1]
        # the conversation goes in here, not in item_head: that is part of every judgement's version
        shown = {**dict(tv0), "prompt": tasks.asked(tv0)}
        parts.append(group_text(g, len(ts), gspec, item_head(s0, shown, gspec)))
        for sid, gs, ver, state in ts:
            n += 1
            s, tv = load(con, sid)
            key[n] = {"sample_id": sid, "grader_version": ver, "gspec": gs, "group": g, "state": state}
            parts.append(item_text(n, g, s["content"]))
    hdr = header_text(d.name, n, len(groups), rv, model)
    (d / "items.md").write_text(hdr + "".join(parts) + "\n")
    (d / "key.json").write_text(json.dumps({"format": KEY_FORMAT, "grader": NAME, "rules": rv, "items": key},
                                           indent=1))
    (d / "grades.jsonl").touch()
    return d


def check(g: dict, gspec: dict) -> None:
    items, _ = rubric_items(gspec.get("rubric", ""))
    got = [int(c["item"]) for c in g["criteria"]]
    assert got == items, f"criteria must cover rubric items {items} in order, got {got}"
    for c in g["criteria"]:
        assert c["met"] in (True, False, "partial"), f"met must be true, false or \"partial\", got {c['met']!r}"
        assert isinstance(c.get("note"), str) and c["note"].strip(), "every criterion needs a note"
    assert isinstance(g.get("minor", []), list) and isinstance(g["summary"], str)


def preview(d: Path) -> None:
    """Computed score and pass per item, grouped by task and sorted, for the consistency pass (does not open the
    key's sample ids: prints only item numbers, decisions and summaries)."""
    k = json.loads((d / "key.json").read_text())["items"]
    rows = {}
    for i, line in enumerate((d / "grades.jsonl").read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            g = json.loads(line)
            e = k[str(g["item"])]
            check(g, e["gspec"])
            sc, ok = score_of(e["gspec"], g["criteria"], g.get("minor", []))
        except Exception as ex:
            print(f"line {i}: {type(ex).__name__}: {ex}")
            continue
        dec = " ".join(f"{c['item']}{'+' if c['met'] is True else '~' if c['met'] == 'partial' else '-'}"
                       for c in g["criteria"])
        rows.setdefault(e["group"], []).append((sc, ok, g["item"], dec, len(g.get("minor", [])), g["summary"]))
    for grp in sorted(rows):
        print(f"\ngroup {grp}")
        for sc, ok, item, dec, nm, summ in sorted(rows[grp], reverse=True):
            print(f"  item {item:3}  {sc:.2f} {'PASS' if ok else 'fail'}  {dec}  minor {nm}  {summ[:110]}")
    done = {x[2] for r in rows.values() for x in r}
    left = sorted(set(map(int, k)) - done)
    print(f"\n{len(done)} graded" + (f"; not yet graded: {left}" if left else ""))


def _judgement(g: dict) -> tuple:
    """The part of a grade the judge decides; two grades with the same judgement get the same score."""
    return g["criteria"], g.get("minor", []), g["summary"]


def import_(con, d: Path, model: str, root: Path, fix=False, reason=None) -> tuple[int, int, list[str]]:
    """Import grades.jsonl as judge_cc grades. Returns (imported, unchanged, errors); unchanged counts lines whose
    judgement is already in.

    A line already imported with a different judgement is an error (it needs --fix), never silently dropped.
    fix: record corrections (graders.add_override, with `reason`), only for lines whose judgement differs from the
    answer's grade as it stands (the batch's grade with its latest correction), so a batch with one corrected line
    adds one correction and leaves the other answers' grades as they are."""
    from . import add_override, effective, _grade_id, _insert
    k = json.loads((d / "key.json").read_text())
    if k.get("format") != KEY_FORMAT:
        raise SystemExit(f"{d} is an old-format batch (before judge_cc versions): export again")
    if k["rules"] != rules_version(root):
        raise SystemExit(f"batch was exported under {k['rules']}, the rules are now {rules_version(root)}: export again")
    if fix and not (reason or "").strip():
        raise SystemExit("import --fix needs --reason: why the judgements are corrected")
    key = k["items"]
    n, unchanged, errs, seen = 0, 0, [], set()
    for i, line in enumerate((d / "grades.jsonl").read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            g = json.loads(line)
            e = key[str(g["item"])]
            assert g["item"] not in seen, "item graded twice"
            check(g, e["gspec"])
            score, passed = score_of(e["gspec"], g["criteria"], g.get("minor", []))
        except Exception as ex:
            errs.append(f"line {i}: {type(ex).__name__}: {ex}")
            continue
        seen.add(g["item"])
        details = {"criteria": g["criteria"], "minor": g.get("minor", []), "summary": g["summary"],
                   "via": "claude-code", "rules": k["rules"], "batch": d.name, "item": g["item"]}
        gid = _grade_id(con, e["sample_id"], NAME, e["grader_version"])
        now = effective(con, gid)[2] if gid else None
        if gid and _judgement(now) == _judgement(g):   # already in, possibly as a correction
            unchanged += 1
        elif fix:
            if gid is None:
                errs.append(f"line {i}: item {g['item']} has no grade to fix; import without --fix")
                continue
            add_override(con, gid, score, passed, details, reason, f"claude-code:{model}")
            n += 1
        elif gid:
            errs.append(f"line {i}: item {g['item']} was already imported with a different judgement; "
                        "import it with --fix to correct it")
        else:
            _insert(con, e["sample_id"], NAME, e["grader_version"], score, passed, details,
                    judge_model=f"claude-code:{model}", judge_raw=line)
            n += 1
    missing = sorted(set(map(int, key)) - seen)
    if missing:
        errs.append(f"not graded: items {missing}")
    con.commit()
    return n, unchanged, errs
