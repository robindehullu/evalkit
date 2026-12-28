"""`evalkit explore NAME --adopt GROUP`: print the config change a study's pick stands for, with its evidence.

The pick and its quality come from explore.summary (explore.pick, explore.judge, explore.trusted); the pick's setup is
rebuilt the way the study built it (explore.candidates, or explore_plan.plan and combine for a study with `consider`)
from the study as the run stored it, and must resolve to the setup the run measured (db.setup_hash): a base config or
a file that changed since makes the evidence another setup's, and adopting is refused.

The change is the whole difference between configs/<base>.yaml and the pick's setup: the group's own `change` in the
study too, as every candidate of the group (the reference included) ran with it, so the pick's numbers are for that
setup. The quality verdict compares the pick with the group's reference only: where the reference itself differs from
the base config, the output says that part is not judged.

Adopt prints `key: old → new` and the `preferred:` text. You edit the yaml.
"""
import json
import time
from pathlib import Path

from . import configs, db, explore, explore_plan, site_config

SETUP_KEYS = ("build", "model", "settings", "args", "env")   # what a study's change may touch (explore.apply_change)


class Refused(Exception):
    """Adopting is refused: the message says why and what to do instead."""


def _run(con, study: str, run_id=None):
    q = "SELECT * FROM explore_run WHERE study=?" + (" AND id=?" if run_id else "") + " ORDER BY id DESC LIMIT 1"
    row = con.execute(q, (study, run_id) if run_id else (study,)).fetchone()
    if not row:
        raise Refused(f"no run of study {study}" + (f" with id {run_id}" if run_id else ""))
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
    base = site_config.files_root(root)
    p = base / "configs" / f"{name}.yaml"
    if not p.exists():
        archived = base / "configs" / "archive" / f"{name}.yaml"
        raise Refused(f"config {name} is archived ({archived.relative_to(base)}): adopt into a config in use"
                      if archived.exists() else f"no file configs/{name}.yaml")
    return p


def _show(v) -> str:
    return json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v


def _same(key, a, b) -> bool:
    """Two values of a setup key mean the same (arguments are text to the engine: 4096 is "4096")."""
    if key == "args" and a is not None and b is not None:
        return [str(x) for x in a] == [str(x) for x in b]
    return a == b


def changed_keys(base: dict, pick: dict) -> list[str]:
    return [k for k in SETUP_KEYS if not _same(k, base.get(k), pick.get(k))]


def change_lines(base: dict, pick: dict) -> list[str]:
    """`key: old → new` for every setup key that differs, and nested mapping keys under settings, model and env."""
    lines = []
    for key in changed_keys(base, pick):
        old, new = base.get(key), pick.get(key)
        if isinstance(old, dict) or isinstance(new, dict):
            old, new = old or {}, new or {}
            for k in sorted(set(old) | set(new)):
                if old.get(k) != new.get(k):
                    lines.append(f"{key}.{k}: {_show(old.get(k))} → {_show(new.get(k))}")
        else:
            lines.append(f"{key}: {_show(old)} → {_show(new)}")
    return lines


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
        out.append(f"text loss: {c['difference']:+.3f} ± {c['margin']:.3f} on {c['n']} positions against the reference's"
                   f" (positive is worse); predictions changed where the reference was sure: {c['changed']} of {c['sure']}")
    if k:
        out.append(f"KL on short text: {k['kl']:.5f} against the reference's, top-1 same {k['top1_same']:.1%}")
    if row["recall_needed"]:
        out.append("long-context recall task: " + {True: "passed", False: "FAILED", None: "not run"}[row["recall"]])
    if ref:
        sp = f"against the reference ({ref['name']}): {explore.versus(row, ref)}"
        sp += f"; {explore.speed(row):.1f} against {explore.speed(ref):.1f} tok/s" if explore.speed(ref) else ""
        if objective and row.get("merit") is not None:
            sp += f"; {row['merit']:.3f}x the reference on weighted speed {json.dumps(objective)}"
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
            sc = (f"text loss {c['difference']:+.3f} ± {c['margin']:.3f} on {c['n']} positions" if c and c["margin"] is not None
                  else f"text loss: {x.get('note')}")
            ratio = x.get("speed_ratio")
            out.append(f"anchor ({a['group']}'s pick {a['pick']}): {sc}; "
                       + (f"{ratio:.2f}x its {'weighted speed' if objective else 'speed'}" if ratio else "speed not compared")
                       + f"; {x['ram_held_mib'] / 1024:+.1f} GiB RAM held"
                       + ("" if x.get("same_weights") else "; other weights too: this compares engine and weights together"))
    return out


def adopt(con, root: Path, study: str, group: str, run_id=None, write=False, log=print) -> None:
    """Print the config change of a group's pick with its evidence. `write` is refused: edit the yaml by hand."""
    if write:
        raise Refused("--write is gone: --adopt prints the change; edit configs/<base>.yaml by hand")
    run = _run(con, study, run_id)
    rspec = json.loads(run["spec"] or "{}")
    s = explore.summary(con, run["id"])
    if group not in s["groups"]:
        raise Refused(f"study {study} run {run['id']} has no group {group}; its groups: {', '.join(s['groups'])}")
    gs = s["groups"][group]
    started = time.strftime("%F", time.localtime(run["started_at"]))
    log(f"study {study}, study run {run['id']} ({run['status']}, started {started}), group {group}")
    if run["status"] != "done":
        log(f"run {run['id']} is {run['status']}, not done: its pick may still change")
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
    rel = path.relative_to(root) if path.is_relative_to(root) else path   # outside the repo: [files] dir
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
    log(f"\nchange to {rel}:")
    for ln in change_lines(base, pick_cfg):
        log("  " + ln)
    note = (f"explore {study} run {run['id']}, {started}: {p['name']} of group {group}, {p['why']}"
            + (f"; against the reference: {explore.versus(row, ref)}" if ref else "")
            + f"; quality {row['quality']}: {row['quality_why']}")
    log(f"preferred: {_show(note)}")
    if ref_differs:
        log(f"\nnote: the group's reference differs from {rel} in {', '.join(ref_differs)} (the study's `change` for"
            " the group). Every candidate ran with it, so it is part of the change, but the quality verdict below"
            " compares the pick with that reference only, not with the config as it stands.")
    log("\nevidence:")
    for ln in evidence(s, group, row, ref, rspec.get("objective")):
        log("  " + ln)
    log("\nthe config's `description` and `info` are left as they are: check they still say what it runs")
    log("\nnothing written: edit the yaml by hand")
