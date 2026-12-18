"""`evalkit explore NAME --adopt GROUP`: the config change a study's pick stands for, with its evidence; `--write`
applies it to the group's base config file.

The pick and its quality come from explore.summary (explore.pick, explore.judge, explore.trusted); the pick's setup is
rebuilt the way the study built it (explore.candidates, or explore_plan.plan and combine for a planned study) from the
study as the run stored it, and must resolve to the setup the run measured (db.setup_hash): a base config or a file
that changed since makes the evidence another setup's, and adopting is refused.

The change is the whole difference between configs/<base>.yaml and the pick's setup: the group's own `change` in the
study too, as every candidate of the group (the reference included) ran with it, so the pick's numbers are for that
setup. The quality verdict compares the pick with the group's reference only: where the reference itself differs from
the base config, the output says that part is not judged.

The file keeps its comments and order: only the lines of the setup keys that change are rewritten (a mapping key by
key), and the config's `preferred:` note, when it has one, names the new evidence. The edited text must load, pass
the config schema, leave every other key as it was and resolve to the pick's setup, or nothing is written and the
change is printed for a hand edit.
"""
import difflib
import json
import subprocess
import time
from pathlib import Path

import yaml

from . import configs, db, explore, explore_plan, specs

SETUP_KEYS = ("build", "model", "settings", "args", "env")   # what a study's change may touch (explore.apply_change)
ORDER = ("engine", *SETUP_KEYS)   # where a setup key the file lacks goes: after the nearest of these before it


class Refused(Exception):
    """Adopting is refused: the message says why and what to do instead."""


class Unwritable(Exception):
    """The change cannot be written into the file's text without losing what the file says."""


# ---------- the pick and its setup ----------

def _run(con, study: str, run_id=None):
    q = "SELECT * FROM explore_run WHERE study=?" + (" AND id=?" if run_id else "") + " ORDER BY id DESC LIMIT 1"
    row = con.execute(q, (study, run_id) if run_id else (study,)).fetchone()
    if not row:
        raise Refused(f"no exploration run of study {study}" + (f" with id {run_id}" if run_id else ""))
    return row


def _axes_key(axes: dict) -> tuple:
    return tuple(sorted((str(k), str(v)) for k, v in (axes or {}).items()))


def rebuilt(con, root: Path, run_id: int, rspec: dict, cfgs: dict) -> dict:
    """{(group, axes): cfg} of a run's candidates, built from the study as the run stored it and today's configs, the
    way the study builds them."""
    if explore_plan.is_planned(rspec):
        facts = rspec.get("facts")
        if facts is None:
            return {}
        cands = explore_plan.plan(rspec, cfgs, facts, root)["candidates"]
        cands += explore_plan.combine(rspec, cfgs, facts, root, cands, explore.summary(con, run_id))[0]
    else:
        cands = explore.candidates(rspec, cfgs)
    return {(c["group"], _axes_key(c["axes"])): c["cfg"] for c in cands}


def _setup(con, cfg: dict) -> dict:
    """A config's resolved setup, read-only (configs.resolve with store=False)."""
    return configs.resolve(con, cfg, store=False)


def _differs(a: dict, b: dict) -> list[str]:
    """The keys in which two resolved setups differ."""
    return sorted(k for k in set(a) | set(b) if k not in db.NOT_SETUP and a.get(k) != b.get(k))


def config_file(root: Path, name: str) -> Path:
    p = root / "configs" / f"{name}.yaml"
    if not p.exists():
        archived = root / "configs" / "archive" / f"{name}.yaml"
        raise Refused(f"config {name} is archived ({archived.relative_to(root)}): adopt into a config in use"
                      if archived.exists() else f"no file configs/{name}.yaml")
    return p


# ---------- the change as yaml text ----------

def _plain(s: str) -> bool:
    """s can be written without quotes, in a flow collection and as a mapping value."""
    try:
        return bool(s) and s == s.strip() and yaml.safe_load(f"[{s}]") == [s] and yaml.safe_load(f"k: {s}") == {"k": s}
    except yaml.YAMLError:
        return False


def _number_like(s: str) -> bool:
    """s reads back as a number with the same spelling (an argument such as 4096: the engine gets text either way)."""
    try:
        v = yaml.safe_load(s)
    except yaml.YAMLError:
        return False
    return isinstance(v, (int, float)) and not isinstance(v, bool) and str(v) == s


def flow(v, quoted=False, numbers=False) -> str:
    """v as one line of yaml in flow style. quoted: every string in double quotes (the style of a list that has them);
    numbers: a string that reads as the same number is written bare."""
    if isinstance(v, dict):
        return "{" + ", ".join(f"{flow(str(k))}: {flow(x, quoted, numbers)}" for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(flow(x, quoted, numbers) for x in v) + "]"
    if isinstance(v, str):
        if not quoted and (_plain(v) or (numbers and _number_like(v))):
            return v
        return json.dumps(v, ensure_ascii=False)
    return json.dumps(v)


def split_comment(line: str) -> tuple[str, str]:
    """(the yaml of a line, its trailing comment with the space before it)."""
    body = line.rstrip("\n")
    try:
        whole = yaml.safe_load(body.strip())
    except yaml.YAMLError:
        return body, ""
    for i, ch in enumerate(body):
        if ch == "#" and i and body[i - 1] in " \t":
            try:
                if yaml.safe_load(body[:i].strip()) == whole:
                    code = body[:i].rstrip()
                    return code, body[len(code):]
            except yaml.YAMLError:
                continue
    return body, ""


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _blank(line: str) -> bool:
    return not line.strip()


def _comment(line: str) -> bool:
    return line.strip().startswith("#")


def _blocks(lines: list[str]) -> dict:
    """{top-level key: (first line, end)}: a key's line and the indented lines after it (trailing blank lines are
    not part of it)."""
    out, i = {}, 0
    while i < len(lines):
        ln = lines[i]
        if ln[:1] not in ("", " ", "\t", "#", "\n") and ":" in ln:
            key, j = ln.split(":", 1)[0].strip(), i + 1
            while j < len(lines) and (lines[j][:1] in (" ", "\t") or _blank(lines[j])):
                j += 1
            while j > i + 1 and _blank(lines[j - 1]):
                j -= 1
            out[key] = (i, j)
            i = j
        else:
            i += 1
    return out


def _children(lines: list[str], start: int, end: int) -> tuple[int, dict]:
    """The entries of a block mapping between start (its key's line) and end: (their indent, {key: (first, end)}).
    An entry's comment lines above it are not part of it."""
    body = [i for i in range(start + 1, end) if not _blank(lines[i]) and not _comment(lines[i])]
    if not body:
        return 0, {}
    ind, out = _indent(lines[body[0]]), {}
    for i in body:
        if _indent(lines[i]) == ind:
            if lines[i].strip().startswith("- ") or ":" not in lines[i]:
                raise Unwritable(f"line {i + 1} is not an entry of a mapping")
            out[lines[i].split(":", 1)[0].strip()] = [i, i + 1]
        elif _indent(lines[i]) > ind and out:
            list(out.values())[-1][1] = i + 1
        else:
            raise Unwritable(f"line {i + 1} is indented less than the mapping's entries")
    return ind, {k: tuple(v) for k, v in out.items()}


def _keep_comment(line: str, new: str) -> str:
    return new + split_comment(line)[1] + "\n"


def _set_line(lines, i, key, value, ind=0, **style) -> str:
    """Line i as `key: value` at indent ind, its trailing comment kept."""
    return _keep_comment(lines[i], " " * ind + f"{key}: {flow(value, **style)}")


def _flow_list_style(code: str) -> dict:
    """How a one-line list is written: every string quoted, or bare where yaml allows it."""
    first = code.split("[", 1)[1].lstrip() if "[" in code else ""
    return {"quoted": True} if first.startswith('"') else {"numbers": True}


def _edit_mapping(lines, key, start, end, old: dict, new: dict) -> list[str]:
    """The lines of block `key` with only the entries that change rewritten."""
    head, rest = lines[start], lines[start + 1:end]
    code, _ = split_comment(head)
    if code.split(":", 1)[1].strip():   # a flow mapping on the key's line
        if any(not _blank(x) and not _comment(x) for x in rest):
            raise Unwritable(f"`{key}` spans several lines in flow style")
        return [_set_line(lines, start, key, new)] + rest
    ind, kids = _children(lines, start, end)
    if not kids:
        return [_set_line(lines, start, key, new)] + rest
    out = {i: [lines[i]] for i in range(start, end)}
    for k in [k for k in old if k not in new]:   # removed
        if k not in kids:
            raise Unwritable(f"`{key}.{k}` is not on a line of its own")
        a, b = kids[k]
        for i in range(a, b):
            out[i] = []
    for k in [k for k in new if k in old and new[k] != old[k]]:   # changed
        if k not in kids:
            raise Unwritable(f"`{key}.{k}` is not on a line of its own")
        a, b = kids[k]
        if any(_comment(lines[i]) for i in range(a + 1, b)):
            raise Unwritable(f"`{key}.{k}` has comments inside it")
        out[a] = [_set_line(lines, a, k, new[k], ind)]
        for i in range(a + 1, b):
            out[i] = []
    added = [" " * ind + f"{k}: {flow(new[k])}\n" for k in new if k not in old]
    if added:
        last = max(b for _, b in kids.values()) - 1
        out[last] = out[last] + added
    if not new:   # every entry removed
        out[start] = [_keep_comment(head, f"{key}: {{}}")]
    return [x for i in range(start, end) for x in out[i]]


def _edit_list(lines, key, start, end, new: list) -> list[str]:
    code, _ = split_comment(lines[start])
    rest = lines[start + 1:end]
    if code.split(":", 1)[1].strip():   # a flow list on the key's line
        if any(not _blank(x) and not _comment(x) for x in rest):
            raise Unwritable(f"`{key}` spans several lines in flow style")
        return [_set_line(lines, start, key, new, **_flow_list_style(code))] + rest
    if any(_comment(x) for x in rest):
        raise Unwritable(f"`{key}` has comments between its items")
    items = [x for x in rest if not _blank(x)]
    ind = _indent(items[0]) if items else 2
    return [lines[start]] + [" " * ind + f"- {flow(x, numbers=True)}\n" for x in new]


def edit_text(text: str, old: dict, new: dict, preferred: str | None = None) -> str:
    """The config file's text with the setup keys that differ between old and new rewritten, and its `preferred:`
    note replaced by `preferred` (when given and the file has one). Every other line stays as it is. Unwritable when
    that is not possible without losing what the file says."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    blocks = _blocks(lines)
    repl, after = {}, {}
    for key in SETUP_KEYS:
        o, n = old.get(key), new.get(key)
        if _same(key, o, n):
            continue
        if n is None:
            raise Unwritable(f"`{key}` would be removed")
        if key not in blocks:
            if key not in ORDER:
                raise Unwritable(f"`{key}` is not in the file")
            before = [k for k in ORDER[:ORDER.index(key)] if k in blocks]
            at = blocks[before[-1]][1] - 1 if before else len(lines) - 1
            after.setdefault(at, []).append(f"{key}: {flow(n, numbers=key == 'args')}\n")
            continue
        start, end = blocks[key]
        if key == "build":
            if end - start > 1 and any(not _blank(x) and not _comment(x) for x in lines[start + 1:end]):
                raise Unwritable("`build` spans several lines")
            repl[start] = ([_set_line(lines, start, key, n)] + lines[start + 1:end], end)
        elif key == "args":
            repl[start] = (_edit_list(lines, key, start, end, n), end)
        else:
            repl[start] = (_edit_mapping(lines, key, start, end, o or {}, n), end)
    if preferred is not None and "preferred" in blocks:
        start, end = blocks["preferred"]
        if any(_comment(x) for x in lines[start + 1:end]):
            raise Unwritable("`preferred` has comments inside it")
        repl[start] = ([_keep_comment(lines[start], f"preferred: {json.dumps(preferred, ensure_ascii=False)}")
                        if end - start == 1 else f"preferred: {json.dumps(preferred, ensure_ascii=False)}\n"], end)
    out, i = [], 0
    while i < len(lines):
        if i in repl:
            new_lines, end = repl[i]
            out += new_lines
            i = end
            out += after.get(end - 1, [])
            continue
        out.append(lines[i])
        out += after.get(i, [])
        i += 1
    return "".join(out)


def _same(key, a, b) -> bool:
    """Two values of a setup key mean the same (arguments are text to the engine: 4096 is "4096")."""
    if key == "args" and a is not None and b is not None:
        return [str(x) for x in a] == [str(x) for x in b]
    return a == b


def changed_keys(base: dict, pick: dict) -> list[str]:
    return [k for k in SETUP_KEYS if not _same(k, base.get(k), pick.get(k))]


def check_text(con, text: str, path: Path, original: dict, pick_hash: str) -> list[str]:
    """What is wrong with a config file's new text: it must load, pass the config schema, keep every key but the
    setup's and `preferred` as it was, and resolve to the pick's setup."""
    try:
        y = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return [f"the text does not load: {e}"]
    errs = specs.check_config(y, str(path.name), stem=path.stem)
    if errs:
        return errs
    others = lambda c: {k: v for k, v in c.items() if k not in (*SETUP_KEYS, "preferred")}
    if others(y) != others(original):
        return ["keys outside the setup changed: "
                + ", ".join(sorted(k for k in set(others(y)) | set(others(original)) if others(y).get(k) != others(original).get(k)))]
    got = db.setup_hash(_setup(con, {**y, "name": path.stem}))
    return [] if got == pick_hash else ["the written file does not resolve to the pick's setup"]


def git_clean(root: Path, path: Path) -> str | None:
    """Why the file may not be written (uncommitted changes, untracked, no git), or None."""
    rel = path.relative_to(root)
    r = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--", str(rel)], capture_output=True, text=True)
    if r.returncode != 0:
        return f"git cannot tell whether {rel} has uncommitted changes: {r.stderr.strip()}"
    if r.stdout.strip():
        return (f"{rel} is not committed" + (" (untracked)" if r.stdout.startswith("??") else " (uncommitted changes)")
                + ": commit it first, so the change adopted is a change of its own")
    return None


# ---------- the evidence ----------

def _gib(mib) -> str:
    return "-" if mib is None else f"{mib / 1024:.1f} GiB"


def evidence(s: dict, group: str, row: dict, ref: dict | None, objective) -> list[str]:
    """The lines that say why the pick is adopted: the pick's why, its quality, speed and RAM against the reference,
    the trade-offs, and the anchor comparison."""
    p = s["groups"][group]["pick"]
    out = [f"why the pick: {p['why']}"]
    q = f"quality: {row['quality']}: {row['quality_why']}"
    if row["quality"] == explore.NOT_MEASURED and explore.trusted(row):
        q += " (trusted unmeasured: its options only move data)"
    out.append(q)
    c, k = row["score"], row["kl"]
    if c and c["margin"] is not None:
        out.append(f"score: {c['difference']:+.3f} ± {c['margin']:.3f} on {c['n']} positions against the reference's"
                   f" (positive is worse); predictions changed where the reference was sure: {c['changed']} of {c['sure']}")
    if k:
        out.append(f"KL on short text: {k['kl']:.5f} against the reference's, top-1 same {k['top1_same']:.1%}")
    if row["recall_needed"]:
        out.append("long-context recall task: " + {True: "passed", False: "FAILED", None: "not run"}[row["recall"]])
    if ref:
        sp = f"against the reference ({ref['name']}): {explore.versus(row, ref)}"
        sp += f"; {explore.speed(row):.1f} against {explore.speed(ref):.1f} tok/s" if explore.speed(ref) else ""
        if objective and row.get("merit") is not None:
            sp += f"; {row['merit']:.3f}x the reference on the objective {json.dumps(objective)}"
        out.append(sp)
    out.append(f"RAM held: {_gib(row['ram_held_mib'])}" + (f" (reference {_gib(ref['ram_held_mib'])})" if ref else ""))
    out += [f"trade-off: {a}" for a in p.get("alternatives") or []]
    a = s.get("anchor")
    if a:
        x = a["groups"].get(group) or {}
        if group == a["group"]:
            out.append("anchor: this group is the study's anchor")
        elif x.get("pick") is None:
            out.append(f"anchor ({a['group']}): no pick to compare with")
        else:
            c = x.get("score")
            sc = (f"score {c['difference']:+.3f} ± {c['margin']:.3f} on {c['n']} positions" if c and c["margin"] is not None
                  else f"score: {x.get('note')}")
            ratio = x.get("speed_ratio")
            out.append(f"anchor ({a['group']}'s pick {a['pick']}): {sc}; "
                       + (f"{ratio:.2f}x its {'objective' if objective else 'speed'}" if ratio else "speed not compared")
                       + f"; {x['ram_held_mib'] / 1024:+.1f} GiB RAM held"
                       + ("" if x.get("same_weights") else "; other weights too: this compares engine and weights together"))
    return out


# ---------- the command ----------

def adopt(con, root: Path, study: str, group: str, run_id=None, write=False, log=print) -> None:
    """Print the config change of a group's pick with its evidence; with write, apply it to configs/<base>.yaml.
    Refused (with why) when there is nothing that may be adopted or the file may not be written."""
    run = _run(con, study, run_id)
    rspec = json.loads(run["spec"] or "{}")
    s = explore.summary(con, run["id"])
    if group not in s["groups"]:
        raise Refused(f"study {study} run {run['id']} has no group {group}; its groups: {', '.join(s['groups'])}")
    gs = s["groups"][group]
    started = time.strftime("%F", time.localtime(run["started_at"]))
    log(f"study {study}, exploration run {run['id']} ({run['status']}, started {started}), group {group}")
    if run["status"] != "done":
        log(f"run {run['id']} is {run['status']}, not done: its pick may still change (--write refuses it)")
    p = gs["pick"]
    if not p:
        raise Refused(f"group {group} has no pick (no complete candidate whose quality may win): nothing to adopt")
    rows = {r["candidate_id"]: r for r in gs["rows"]}
    row, ref = rows[p["candidate_id"]], next((r for r in gs["rows"] if r["is_reference"]), None)
    cand = con.execute("SELECT * FROM explore_candidate WHERE id=?", (p["candidate_id"],)).fetchone()
    base_name = cand["base_config"] or rspec["groups"][group]["base"]
    cfgs = configs.load_all(root)
    if base_name not in cfgs:
        raise Refused(f"the group's base config {base_name} is gone")
    path = config_file(root, base_name)
    rel = path.relative_to(root)
    base = cfgs[base_name]
    log(f"pick: {p['name']} ({p['why']})")
    base_setup = _setup(con, base)
    built = rebuilt(con, root, run["id"], rspec, cfgs)
    ref_cfg = built.get((group, _axes_key(ref["axes"]))) if ref else None
    ref_differs = _differs(_setup(con, ref_cfg), base_setup) if ref_cfg is not None else []
    if row["is_reference"]:
        log(f"the pick is the group's reference: the study found nothing better than where it started; nothing to"
            " change" + (f". That reference differs from {rel} in {', '.join(ref_differs)} (the study's `change` for"
                         " the group, or its reference levels): where the study started, not what it found; change"
                         " the config by hand if you mean it" if ref_differs else ""))
        return
    if db.setup_hash(base_setup) == cand["hash"]:
        log(f"{rel} already is the pick's setup: nothing to change")
        return
    if not explore.trusted(row):
        raise Refused(f"the pick's quality is not trusted ({row['quality']}: {row['quality_why']})")
    pick_cfg = built.get((group, _axes_key(row["axes"])))
    if pick_cfg is None:
        raise Refused(f"the pick's setup cannot be rebuilt from the study as run {run['id']} stored it")
    pick_setup = _setup(con, pick_cfg)
    if db.setup_hash(pick_setup) != cand["hash"]:
        stored = json.loads(cand["spec"]) if cand["spec"] else {}
        raise Refused(f"{rel} with the pick's change is no longer the setup run {run['id']} measured (it differs in"
                      f" {', '.join(_differs(pick_setup, stored)) or 'its identity'}): the config or its files changed"
                      " since, so the evidence is another setup's. Run the study again")
    keys = changed_keys(base, pick_cfg)
    if not keys:
        raise Refused(f"the pick's setup differs from {rel} only outside its yaml keys: nothing to write")
    log(f"\nWriting it makes a new config version of {base_name}: the config's earlier answers go out of date and are"
        " run again.")
    note = None
    if base.get("preferred"):
        note = (f"explore {study} run {run['id']}, {started}: {p['name']} of group {group}, {p['why']}"
                + (f"; against the reference: {explore.versus(row, ref)}" if ref else "")
                + f"; quality {row['quality']}: {row['quality_why']}")
    text = path.read_text()
    original = yaml.safe_load(text)
    try:
        new_text = edit_text(text, base, pick_cfg, note)
        problems = check_text(con, new_text, path, original, cand["hash"])
    except Unwritable as e:
        new_text, problems = None, [str(e)]
    log(f"\nchange to {rel} ({', '.join(keys)}"
        + ("; and its `preferred:` note, as the evidence changes" if note else "") + "):")
    if new_text is not None and not problems:
        for ln in list(difflib.unified_diff(text.splitlines(), new_text.splitlines(), f"{rel} (now)",
                                            f"{rel} (adopted)", n=0, lineterm=""))[2:]:
            log("  " + ln)
    else:
        log(f"  it cannot be written into the file's text ({'; '.join(problems)}); change it by hand:")
        for k in keys:
            log(f"  {k}: {flow(base.get(k))}\n  ->  {flow(pick_cfg.get(k))}")
    if ref_differs:
        log(f"\nnote: the group's reference differs from {rel} in {', '.join(ref_differs)} (the study's `change` for"
            " the group). Every candidate ran with it, so it is part of the change, but the quality verdict below"
            " compares the pick with that reference only, not with the config as it stands.")
    log("\nevidence:")
    for ln in evidence(s, group, row, ref, rspec.get("objective")):
        log("  " + ln)
    log("\nthe config's `description` and `info` are left as they are: check they still say what it runs")
    if not write:
        log("\nnothing written: --write applies it (refused while the file has uncommitted changes)")
        return
    if run["status"] != "done":
        raise Refused(f"run {run['id']} is {run['status']}, not done: its pick may still change. Continue the study first")
    if new_text is None or problems:
        raise Refused(f"{rel} not written: {'; '.join(problems)}")
    why = git_clean(root, path)
    if why:
        raise Refused(why)
    path.write_text(new_text)
    if path.read_text() != new_text or check_text(con, path.read_text(), path, original, cand["hash"]):
        raise Refused(f"{rel} was written but does not read back as the pick's setup: check it by hand (git diff)")
    log(f"\nwrote {rel}. Commit it, then `evalkit sync` records the new config version; its suites are queued apart"
        " (full suites judge the chosen config, never choose between setups).")
