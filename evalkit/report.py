"""Text reports. Every number comes from the views in evalkit/views.py (which answers count, the primary grade, pass,
n/a); this module only picks the rows and formats them."""
from . import views


def samples_for(con, suite: dict, config_names=None, all_versions=False):
    """The newest valid answer per config, question version and rep of a resolved suite (the answers to grade).
    all_versions: also the answers to older versions of its questions."""
    q = (f"SELECT f.sample_id AS id, f.* FROM fact_answer f WHERE f.valid AND f.is_newest AND f.params_hash = ?"
         f" AND f.rep <= ? AND f.task_id IN ({','.join('?' * len(suite['task_ids']))})"
         + ("" if all_versions else " AND NOT f.outdated_task"))
    rows = con.execute(q, [suite["params_hash"], suite["reps"], *suite["task_ids"]]).fetchall()
    return [r for r in rows if not config_names or r["config"] in config_names]


def fmt(x, nd=2):
    return "-" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


def report(con, suite, config_names=None, by=None, all_versions=False, title=None, root=None):
    """suite: one resolved suite, or a list of them (a collection's parts; title = the collection). The suites and
    what each config can take are those the database last synced (`evalkit sync`)."""
    if root is None:
        from .paths import root as evalkit_root
        root = evalkit_root()
    from . import sync
    due = sync.due(con, root)
    if due:
        print(f"note: a sync is due ({', '.join(due)} changed): the numbers below are as of the last sync")
    ps = suite if isinstance(suite, list) else [suite]
    scope = title or ps[0]["name"]
    want = (lambda c: c in config_names) if config_names else (lambda c: True)
    rows = [r for r in con.execute(f"SELECT * FROM ({views.leaderboard_sql(by, all_versions)}) WHERE scope = ?",
                                   (scope,)) if want(r["config"])]
    if not rows:
        print("no answers for this suite/params yet")
        return
    n_tasks = len({t for p in ps for t in p["task_ids"]})
    hdr = ["config", by or "", "answers", "graded", "out of date", "score", "pass%", "generation tok/s", "tokens/answer",
           "draft acc%", "VRAM MiB"]
    lines = [hdr]
    for r in sorted(rows, key=lambda r: (r["config"], str(r["key"]) if by else "")):
        lines.append([r["config"], (r["key"] or "") if by else "", f"{r['answers']}", f"{r['graded']}",
                      # still counted until a rerun replaces them: answer format not enforced, or an older
                      # version of the config (fact_answer.outdated_format, outdated_config)
                      str(r["out_of_date"] or ""),
                      fmt(r["score"]), fmt(None if r["pass"] is None else 100 * r["pass"], 0),
                      fmt(r["tps"], 1), fmt(None if r["tokens"] is None else round(r["tokens"])),
                      fmt(None if r["draft_accept"] is None else 100 * r["draft_accept"], 0), fmt(r["vram"])])
    widths = [max(len(str(l[i])) for l in lines) for i in range(len(hdr))]
    if len(ps) == 1 and not title:
        print(f"suite {ps[0]['name']}: {n_tasks} tasks x {ps[0]['reps']} reps, params {ps[0]['params_hash']}")
    else:
        print(f"collection {title}: {n_tasks} tasks from "
              + ", ".join(f"{p['name']} ({len(p['task_ids'])}x{p['reps']})" for p in ps))
    for i, l in enumerate(lines):
        print("  ".join(str(c).ljust(w) for c, w in zip(l, widths)).rstrip())
        if i == 0:
            print("  ".join("-" * w for w in widths))
    # questions a config cannot take (no vision, prompt larger than its context) are n/a: never in its score
    configs = sorted({r["config"] for r in rows})
    tids = sorted({t for p in ps for t in p["task_ids"]})
    na = con.execute(f"SELECT config, na, COUNT(*) AS n FROM config_task_na WHERE config IN"
                     f" ({','.join('?' * len(configs))}) AND task_id IN ({','.join('?' * len(tids))})"
                     f" GROUP BY config, na ORDER BY config, na", (*configs, *tids)).fetchall()
    for r in rows:
        if (r["builds"] or 0) > 1 and not by:   # answers kept across a build accepted as the same (evalkit/builds.py)
            print(f"{r['config']}: its answers come from {r['builds']} builds of its engine (speeds mix them)")
    for r in na:
        print(f"n/a, not in its score: {r['config']}: {r['n']} question{'s' if r['n'] > 1 else ''} ({r['na']})")
