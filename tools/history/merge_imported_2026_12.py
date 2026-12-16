# HISTORY, NOT RUNNABLE: written for the database before schema 4. It reads and writes columns that no longer exist
# (`config_id`, `config.spec`), so it fails on today's database; the documented undo of what it did fails the same way.
# Kept as the record of how the imported November answers were filed under the configs that reproduce their setup.
# Do not run it.
"""One-off (2026-12-14): file the imported November answers under the configs that reproduce their setup.

Evidence (checked 2026-12-14): the llama-swap entries in ~/llm/config.yaml are unchanged since the November rounds
(backups ~/llm/config.yaml.bak-*, llama-swap journal); the GGUF files are the same (sizes and mtimes of 2026-11-06 /
2026-11-14, sha256 in ~/llm/models.txt and ~/models/flashnext-q2.sha256); the November harnesses sent no sampling,
like evalkit's llama-swap configs, so the server's cmd-line sampling applied both times. Only the llama.cpp build
differs: v0.9.0 (cd959bae9) then, b13171 (88405c1af) since 2026-12-13. Each config yaml records that in `imported:`.

Only config names change: the imported rows keep their own spec and hash (so they are never reused for new runs),
and get imported=1 and their own engine_build from `evalkit sync`. Reports and the dashboard group by name and count
the newest answer per question and rep (fact_answer.is_newest).

Run from the repo root on the desktop: .venv/bin/python tools/merge_imported_2026_12.py [--apply]
Without --apply: dry run. --apply first copies the database to data/evalkit-before-merge-imported-20261214.sqlite.
Undo: the same UPDATE with the names swapped (rows whose spec endpoint type is legacy/imported), then evalkit sync."""
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from evalkit import catalog, configs, db  # noqa: E402
from names_2026_12 import IMPORTED_MERGED  # noqa: E402

APPLY = "--apply" in sys.argv
DB = ROOT / "data" / "evalkit.sqlite"
BACKUP = ROOT / "data" / "evalkit-before-merge-imported-20261214.sqlite"


def main():
    known = configs.load_all(ROOT)
    con = db.connect(DB)
    types = ",".join(f"'{t}'" for t in catalog.IMPORTED_ENDPOINTS)
    plan = []
    for old, new in IMPORTED_MERGED.items():
        if new not in known or "imported" not in known[new]:
            sys.exit(f"configs/{new}.yaml missing or has no imported: block")
        ids = [r["id"] for r in con.execute(
            f"SELECT id FROM config WHERE name=? AND json_extract(spec, '$.endpoint.type') IN ({types})", (old,))]
        n = con.execute(f"SELECT COUNT(*) FROM sample WHERE config_id IN ({','.join('?' * len(ids)) or 'NULL'})",
                        ids).fetchone()[0]
        print(f"{old} -> {new}: config rows {ids}, {n} answers")
        plan.append((old, new))
    if not APPLY:
        print("dry run; pass --apply")
        return
    with sqlite3.connect(BACKUP) as dst:
        con.backup(dst)
    print(f"backup: {BACKUP.relative_to(ROOT)}")
    for old, new in plan:
        con.execute(f"UPDATE config SET name=? WHERE name=? AND json_extract(spec, '$.endpoint.type') IN ({types})",
                    (new, old))
    con.commit()
    catalog.sync_models(con, ROOT)
    catalog.sync_configs(con, ROOT)
    con.commit()
    for r in con.execute("SELECT config, config_id, imported, engine_build, quant, context, sampling FROM dim_config"
                         " WHERE config IN (%s) ORDER BY config, config_id" % ",".join("?" * len(plan)),
                         [n for _, n in plan]):
        print(dict(r))


if __name__ == "__main__":
    main()
