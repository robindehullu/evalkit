"""Judge through a Claude Code session instead of the API (no key needed), following the evalkit-judge skill.

  evalkit judge status                          what waits (never judged) and what is stale (judged under older rules)
  evalkit judge export [-s SUITE] [-c CONFIG] [--regrade] [--limit N]
                                                -> data/judge/<batch>/items.md + key.json + grades.jsonl
  (Claude grades the items in the session following judging/SKILL.md, one JSON object per line in grades.jsonl)
  evalkit judge import data/judge/<batch> --model claude-opus-5-5
  evalkit judge import data/judge/<batch> --fix  after correcting lines in grades.jsonl: adds a +fix grade only for
                                                the lines whose judgement differs from the answer's latest grade

The rules live in judging/SKILL.md (also installed as the Claude Code skill evalkit-judge). Their text is part of
the grader version, so changing the rules makes every earlier judgement stale (export --regrade grades them again).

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

from .. import db
from . import judge as J

FORMULA = "v1"  # change the name when score_of changes
MINOR_STEP, MINOR_MAX = 0.05, 3


def rules_path(root: Path) -> Path:
    return root / "judging" / "SKILL.md"


def rules_version(root: Path) -> str:
    return "rules-" + hashlib.sha256(rules_path(root).read_bytes()).hexdigest()[:8]


def version(gspec: dict, model: str, root: Path) -> str:
    return "cc-" + db.sha([J.SYSTEM, J.TEMPLATE, gspec, "claude-code", model, rules_path(root).read_text(),
                           FORMULA])[:12]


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


def pending(con, sample_ids, load, specs_of, model, root, regrade=False):
    """(sid, gspec, version, state): state 'new' = never judged, 'stale' = judged only under other rules."""
    todo = []
    for sid in sample_ids:
        s, tv = load(con, sid)
        if s["status"] != "ok":
            continue
        for gspec in specs_of(tv, s):
            if gspec["type"] != "judge":
                continue
            ver = version(gspec, model, root)
            vers = [r[0] for r in con.execute("SELECT grader_version FROM grade WHERE sample_id=? AND grader='judge'",
                                              (sid,))]
            if not vers:
                todo.append((sid, gspec, ver, "new"))
            elif regrade and not any(v == ver or v.startswith(ver + "+") for v in vers):
                todo.append((sid, gspec, ver, "stale"))
    return todo


def words(text: str) -> int:
    return len(re.findall(r"\S+", text or ""))


def export(con, todo, load, outroot: Path, model: str, root: Path, limit=None) -> Path:
    rnd = random.Random(time.time_ns())
    todo = list(todo)
    rnd.shuffle(todo)
    if limit:
        todo = todo[:limit]
    groups = {}
    for t in todo:
        groups.setdefault(load(con, t[0])[1]["task_id"], []).append(t)
    d = outroot / time.strftime("%Y%m%d-%H%M%S")
    d.mkdir(parents=True)
    rv = rules_version(root)
    key, parts, n = {}, [], 0
    for g, (task_id, ts) in enumerate(groups.items(), 1):
        s0, tv0 = load(con, ts[0][0])
        gspec = ts[0][1]
        built = J.build(s0, tv0, gspec)["messages"][0]["content"]
        head = built.split("<answer>")[0].rstrip()
        items, bar = rubric_items(gspec.get("rubric", ""))
        parts.append(f"\n\n## Group {g}: {len(ts)} answers to one task\n\nRubric items {items}, pass bar "
                     f"{sorted(bar)}.\n\n{head}\n")
        for sid, gs, ver, state in ts:
            n += 1
            s, tv = load(con, sid)
            key[n] = {"sample_id": sid, "grader_version": ver, "gspec": gs, "group": g, "state": state}
            parts.append(f"\n### Item {n} (group {g}, {words(s['content'])} words)\n\n<answer>\n"
                         f"{s['content'] or '(empty answer)'}\n</answer>\n")
    hdr = (f"# Judge batch {d.name}: {n} items in {len(groups)} groups\n\n"
           f"Grade with the evalkit-judge skill, {rv} (judging/SKILL.md). Judge model: {model} via Claude Code.\n"
           "Write one JSON object per item to grades.jsonl in this folder:\n"
           '`{"item": N, "criteria": [{"item": 1, "met": true|"partial"|false, "note": "..."}, ...], '
           '"minor": ["..."], "summary": "..."}`\n\nDo not open key.json.\n')
    (d / "items.md").write_text(hdr + "".join(parts) + "\n")
    (d / "key.json").write_text(json.dumps({"rules": rv, "items": key}, indent=1))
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


def _latest_judgement(con, sid) -> tuple | None:
    r = con.execute("SELECT details FROM grade WHERE sample_id=? AND grader='judge'"
                    " ORDER BY created_at DESC, id DESC LIMIT 1", (sid,)).fetchone()
    return _judgement(json.loads(r[0])) if r else None


def import_(con, d: Path, model: str, insert, root: Path, fix=False) -> tuple[int, int, list[str]]:
    """Import grades.jsonl. Returns (imported, unchanged, errors); unchanged counts lines whose grade is already in.

    A line already imported with a different judgement is an error (it needs --fix), never silently dropped.
    fix: import as corrections, only for lines whose judgement differs from the answer's latest grade, so a batch
    with one corrected line adds one +fix grade and leaves the other answers' grades as they are."""
    k = json.loads((d / "key.json").read_text())
    if "items" not in k:
        raise SystemExit(f"{d} is an old-format batch; import it with an older evalkit")
    if k["rules"] != rules_version(root):
        raise SystemExit(f"batch was exported under {k['rules']}, the rules are now {rules_version(root)}: export again")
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
        if fix:
            prev = _latest_judgement(con, e["sample_id"])
            if prev is None:
                errs.append(f"line {i}: item {g['item']} has no grade to fix; import without --fix")
                continue
            if prev == _judgement(g):
                unchanged += 1
                continue
        ver = e["grader_version"] + (f"+fix{int(time.time())}" if fix else "")
        if con.execute("SELECT 1 FROM grade WHERE sample_id=? AND grader='judge' AND grader_version=?",
                       (e["sample_id"], ver)).fetchone():  # the insert would be ignored: say so instead of counting it
            if _latest_judgement(con, e["sample_id"]) == _judgement(g):  # already in, possibly as a later +fix
                unchanged += 1
            else:
                errs.append(f"line {i}: item {g['item']} was already imported with a different judgement; "
                            + ("run the import again" if fix else "import it with --fix to correct it"))
            continue
        insert(con, e["sample_id"], "judge", ver, score, passed,
               {"criteria": g["criteria"], "minor": g.get("minor", []), "summary": g["summary"],
                "via": "claude-code", "rules": k["rules"], "formula": FORMULA, "batch": d.name, "item": g["item"]},
               judge_model=f"claude-code:{model}", judge_raw=line)
        n += 1
    missing = sorted(set(map(int, key)) - seen)
    if missing:
        errs.append(f"not graded: items {missing}")
    con.commit()
    return n, unchanged, errs
