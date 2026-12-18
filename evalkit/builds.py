"""Which other build of an engine counts as a config version's setup.

A config version's identity includes its engine's build (configs.resolve, `build`), so a new llama.cpp commit makes a
new version of every config, and their answers out of date. Most commits change nothing we run. Another build counts
as the same setup when a study measured it against the version's own build and found the same predictions:

  1. A study compares the two builds (explore/<name>.yaml): a group per setup, an axis whose levels set `build` to
     the old and the new build's path, the old one as the reference, two rounds, `race: false`.
  2. `evalkit builds accept STUDY` judges each group (verdicts) and, for every config version whose server setup is
     the group's reference, stores in table accepted_build the hash that setup has on the other build.
  3. db.version_for then gives that version for the other build's hash: sync and runs keep it current, and its
     answers stay current. A build nobody compared, or one that failed, still makes a new version.

What counts as the same (verdicts): a finished study; both builds measured in two complete rounds; the two setups
differ only in `build`; both builds from a clean checkout with a commit; next-token distributions at every position
the probe reads, with a mean KL divergence of at most explore.PROBE's kl_max and the same most likely token at
explore.BUILD_TOP1 of the positions; the reference against itself within the same limits. Speed is recorded, not
judged: the answers stay, and a leaderboard row whose answers come from two builds says so (fact_answer.engine_build).

The reference must be the build the config version was stored with, not a build accepted for it later, so small
differences cannot add up over several upgrades. The comparison reads ~290 tokens of plain text: it does not see
images, long contexts or the drafter (`same_answers`, the greedy decode texts, is shown for those, not judged).
"""
import json
import statistics
import time
from pathlib import Path

from . import db

# keys of a resolved spec that are no part of what the server is: one study group covers every config that needs the
# same server (two configs that differ only in sampling, request extras or answer-format enforcement)
NOT_SERVER = (*db.NOT_SETUP, "sampling", "request_extra", "structured_output")


def server_setup(spec: dict) -> dict:
    """The part of a resolved spec that decides how its server runs."""
    return {k: v for k, v in spec.items() if k not in NOT_SERVER}


def _build_name(build: dict | None) -> str:
    b = build or {}
    return (b.get("commit") or "")[:9] or " ".join(b.get("version") or []) or "an unknown build"


def _ratio(a, b):
    return a / b if a and b else None


def _prefill_ratio(cand: dict, ref: dict):
    rs = [_ratio((cand["prefill"].get(d) or {}).get("prompt_tps"), (ref["prefill"].get(d) or {}).get("prompt_tps"))
          for d in ref["prefill"]]
    rs = [r for r in rs if r]
    return statistics.median(rs) if rs else None


def verdicts(con, run_id: int) -> list[dict]:
    """Per candidate of a study run that is not its group's reference: whether its build counts as the reference's
    (`ok`, or the `reasons` it does not), with the evidence."""
    from . import explore
    run = con.execute("SELECT * FROM explore_run WHERE id = ?", (run_id,)).fetchone()
    s = explore.summary(con, run_id)
    specs = {r["id"]: json.loads(r["spec"]) if r["spec"] else None for r in con.execute(
        "SELECT id, spec FROM explore_candidate WHERE explore_run_id = ?", (run_id,))}
    kl_max, top1, positions = explore.PROBE["kl_max"], explore.BUILD_TOP1, explore.PROBE["kl_positions"]
    within = lambda k: k is not None and k["n"] >= positions and k["kl"] <= kl_max and k["top1_same"] >= top1
    out = []
    for g, gs in s["groups"].items():
        ref = next((r for r in gs["rows"] if r["is_reference"]), None)
        for r in gs["rows"]:
            if r is ref or (r["out_reason"] or "").startswith("dropped"):
                continue
            rspec, cspec = specs.get(ref["candidate_id"]) if ref else None, specs.get(r["candidate_id"])
            v = {"group": g, "candidate": r["name"], "candidate_id": r["candidate_id"], "reference_spec": rspec,
                 "spec": cspec, "kl": r["kl"], "noise": gs["kl_noise"], "same_answers": r["same_answers"],
                 "speed_ratio": _ratio(explore.speed(r), explore.speed(ref)) if ref and r["rounds"] else None,
                 "prefill_ratio": _prefill_ratio(r, ref) if ref else None, "reasons": []}
            why = v["reasons"]
            if run["status"] != "done":
                why.append(f"the study run is {run['status']}, not done")
            if ref is None:
                why.append("the group has no reference")
                out.append({**v, "ok": False})
                continue
            if rspec is None or cspec is None:
                why.append("a candidate has no stored setup")
            else:
                if {k: x for k, x in server_setup(rspec).items() if k != "build"} != \
                        {k: x for k, x in server_setup(cspec).items() if k != "build"}:
                    why.append("its setup differs from the reference's in more than the build")
                if rspec.get("build") == cspec.get("build"):
                    why.append("it runs the reference's own build")
                for who, sp in (("the reference", rspec), ("it", cspec)):
                    b = sp.get("build") or {}
                    if not b.get("commit") or b.get("dirty") is not False:
                        why.append(f"{who} was not built from a clean checkout with a known commit")
            if min(r["rounds"], ref["rounds"]) < 2:
                why.append(f"{min(r['rounds'], ref['rounds'])} complete round(s); two are needed")
            k = r["kl"]
            if k is None or k["n"] < positions:
                why.append(f"next-token distributions not measured at all {positions} positions")
            else:
                if k["kl"] > kl_max:
                    why.append(f"KL {k['kl']:.5f} is above {kl_max}")
                if k["top1_same"] < top1:
                    why.append(f"the same top token at {k['top1_same']:.1%} of the positions, below {top1:.0%}")
            if not within(gs["kl_noise"]):
                why.append("the reference against itself is not measured or not within the limits (noise floor)")
            out.append({**v, "ok": not why})
    return out


def _covered(con, rspec: dict) -> list:
    """The native config versions whose server setup is the reference candidate's: what a verdict speaks for."""
    want = server_setup(rspec)
    return [r for r in con.execute(
        "SELECT cv.id, cv.version, cv.spec, c.name FROM config_version cv JOIN config c ON c.id = cv.config_id"
        " WHERE cv.provenance = ? ORDER BY c.name, cv.version", (db.NATIVE,))
        if server_setup(json.loads(r["spec"])) == want]


def accept(con, root: Path, study: str, run_id: int | None = None, dry_run=False, log=print) -> int:
    """Accept the builds a study run shows to be the same as their reference: for each passing verdict, every config
    version covered gets a row in accepted_build. Refused for a config that already has a version of its own on the
    other build (its answers would belong to two versions). dry_run: say what would be accepted and write nothing.
    Then the configs' current versions are refreshed (catalog.sync_configs). Returns the rows added."""
    q = "SELECT id, status FROM explore_run WHERE study = ?" + (" AND id = ?" if run_id else "") + " ORDER BY id DESC"
    run = con.execute(q, (study, run_id) if run_id else (study,)).fetchone()
    if not run:
        raise KeyError(f"no exploration run of study {study}" + (f" with id {run_id}" if run_id else ""))
    log(f"study {study}, exploration run {run['id']} ({run['status']}): limits KL <= {_limits()[0]},"
        f" top-1 same >= {_limits()[1]:.0%}")
    added, now = 0, time.time()
    for v in verdicts(con, run["id"]):
        k = v["kl"]
        speed = lambda x: "-" if x is None else f"{x - 1:+.1%}"
        sa = v["same_answers"]
        head = (f"{v['group']}/{v['candidate']} ({_build_name((v['spec'] or {}).get('build'))} against"
                f" {_build_name((v['reference_spec'] or {}).get('build'))}): "
                + (f"KL {k['kl']:.5f}, top-1 same {k['top1_same']:.1%}" if k else "KL not measured")
                + f", decode {speed(v['speed_ratio'])}, prefill {speed(v['prefill_ratio'])}"
                + (f", greedy answers {sa[0]}/{sa[1]} the same (not judged)" if sa else ""))
        if not v["ok"]:
            log(f"{head}\n  not accepted: {'; '.join(v['reasons'])}")
            continue
        covered = _covered(con, v["reference_spec"])
        if not covered:
            log(f"{head}\n  the same, but no config version has the reference's setup: nothing to accept")
            continue
        log(head)
        for r in covered:
            spec = {**{k: x for k, x in json.loads(r["spec"]).items() if k != "launch"}, "build": v["spec"]["build"]}
            h = db.config_hash(r["name"], spec)
            have = db.version_for(con, h)
            if have == r["id"]:
                log(f"  {r['name']} v{r['version']}: accepted before")
                continue
            if have is not None:
                n = con.execute("SELECT version FROM config_version WHERE id = ?", (have,)).fetchone()
                log(f"  {r['name']} v{r['version']}: refused, the other build is already its version v{n[0]}"
                    " with answers of its own")
                continue
            log(f"  {r['name']} v{r['version']}: {'would be accepted' if dry_run else 'accepted'}")
            if not dry_run:
                con.execute("INSERT INTO accepted_build(config_version_id, hash, spec, explore_run_id, candidate_id, kl,"
                            " top1_same, speed_ratio, prefill_ratio, accepted_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (r["id"], h, db.jdump(spec), run["id"], v["candidate_id"], k["kl"], k["top1_same"],
                             v["speed_ratio"], v["prefill_ratio"], now))
                added += 1
    if added:
        from . import catalog
        con.commit()
        catalog.sync_configs(con, root, log)   # a config whose yaml already names the other build is current again
        con.commit()
    return added


def _limits():
    from . import explore
    return explore.PROBE["kl_max"], explore.BUILD_TOP1


def listing(con) -> list[dict]:
    """Every accepted build, newest first: the config version, its own build and the one accepted for it."""
    rows = con.execute(
        "SELECT a.*, c.name AS config, cv.version, cv.spec AS version_spec, e.study FROM accepted_build a"
        " JOIN config_version cv ON cv.id = a.config_version_id JOIN config c ON c.id = cv.config_id"
        " JOIN explore_run e ON e.id = a.explore_run_id ORDER BY a.accepted_at DESC, a.id DESC").fetchall()
    return [{"config": r["config"], "version": r["version"],
             "own": _build_name(json.loads(r["version_spec"]).get("build")),
             "accepted": _build_name(json.loads(r["spec"]).get("build")), "study": r["study"],
             "explore_run_id": r["explore_run_id"], "kl": r["kl"], "top1_same": r["top1_same"],
             "speed_ratio": r["speed_ratio"], "prefill_ratio": r["prefill_ratio"],
             "accepted_at": r["accepted_at"]} for r in rows]


def only_build_changed(con, name: str, spec: dict) -> tuple[str, str] | None:
    """(the old build, the new) when config `name` resolves to a setup it has no version for, and its current version
    differs from it only in the build; else None. For sync and dry runs, to say how the answers can stay current."""
    if db.version_for(con, db.config_hash(name, spec)) is not None:
        return None
    row = con.execute("SELECT cv.spec FROM config_version cv JOIN config c ON c.id = cv.config_id WHERE c.name = ?"
                      " AND cv.provenance = ? ORDER BY cv.is_current DESC, cv.version DESC LIMIT 1",
                      (name, db.NATIVE)).fetchone()
    if not row:
        return None
    old = json.loads(row[0])
    strip = lambda s: {k: v for k, v in s.items() if k not in (*db.NOT_SETUP, "build")}
    if strip(old) != strip(spec) or old.get("build") == spec.get("build"):
        return None
    return _build_name(old.get("build")), _build_name(spec.get("build"))


def new_version_hint(name: str, builds: tuple[str, str]) -> str:
    return (f"config {name}: only its build changed ({builds[0]} -> {builds[1]}), so its answers go out of date."
            " To keep them, compare the two builds in a study (`build` in a change) and run `evalkit builds accept"
            " <study>` (README, \"A new build of the engine\")")
