"""Structured output: enforce a task's answer format at decoding time, by default, wherever the server can.

A task whose prompt ends with lines of the form `ANSWER: <value>` (or `ANSWER1: <value>` ... `ANSWERn: <value>`)
expects its reply to end with exactly those lines. Every config that can enforce that sends such tasks a llama.cpp
GBNF grammar, so the reply cannot end any other way:

- free text first (the working the prompt asks for), then the answer lines, then the end of the reply;
- a value is an integer (`-?[0-9]+`, no units, commas or markdown) when every accepted answer is an integer,
  otherwise any text on one line.

Only the reply text is constrained. llama.cpp applies the grammar after the reasoning block, so thinking is unchanged
(checked 2026-12-14 with Qwen4-35B-A3B and llama.cpp 88405c1af: identical reasoning with and without the grammar).

Not constrained: tasks without answer lines. That includes every format task (instructions.*: JSON keys, acrostics,
word counts), whose format is what they measure, and coding tasks (one python block).

Which configs: on by default for llama.cpp servers (`endpoint.type: llama-server`, and `openai`, which here is always
llama-swap). Off for `command` endpoints (they may ignore an unknown `grammar` field silently) and for imported
answers. A config can opt out with `structured_output: false`.

Each answer on a constrained task carries `sample.structured`, refreshed by mark() at the start of every run:
  enforced   sent with the current grammar
  conforms   made without the grammar, but already ends exactly as the grammar requires, so the grammar would not have
             changed it: kept as it is
  capped     made without the grammar and cut off by the token limit; the grammar adds no tokens, so it would have been
             cut off too: kept as it is
  stale      made without the grammar (or with an older one) and breaks the format: possibly different with the grammar.
             It still counts in reports until a run replaces it; any run of a suite containing it does (runner).
  unenforced the config cannot enforce structured output (imported answers, command endpoints): kept as it is
NULL means the task has no answer lines. A replaced stale answer keeps its row with status 'superseded'.
"""
import json
import re

ENFORCING_ENDPOINTS = ("llama-server", "openai")
LINE = re.compile(r"^(ANSWER\d*):\s*<value>\s*$")
VALUE = {"int": ("-?[0-9]+", '"-"? [0-9]+'), "line": ("[^\n]+", "[^\\n]+")}   # kind -> (python regex, GBNF)
KEEP = ("enforced", "conforms", "capped", "unenforced")


def enforces(spec: dict) -> bool:
    """Whether answers of this config get the grammar (spec: a resolved config spec or a stored config.spec)."""
    if spec.get("structured_output") is False:
        return False
    return spec.get("endpoint", {}).get("type") in ENFORCING_ENDPOINTS


def answer_labels(prompt: str | None) -> list[str]:
    """The answer-line labels a prompt ends with, in order: ['ANSWER'] or ['ANSWER1', ..., 'ANSWER4']; [] if none."""
    labels = []
    for line in reversed((prompt or "").rstrip().splitlines()):
        m = LINE.match(line.strip())
        if not m:
            break
        labels.append(m.group(1))
    return labels[::-1]


def _is_int(v) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return True
    return isinstance(v, str) and re.fullmatch(r"-?\d+", v.strip()) is not None


def value_kind(golden) -> str:
    """'int' when every accepted answer is an integer, else 'line'."""
    vals = golden if isinstance(golden, list) else [golden]
    return "int" if vals and all(_is_int(v) for v in vals) else "line"


def shape(prompt: str | None, goldens: dict) -> list[tuple[str, str]]:
    """[(label, kind), ...] of the answer lines a prompt asks for. goldens: {label: accepted answer(s)}."""
    return [(lab, value_kind(goldens.get(lab))) for lab in answer_labels(prompt)]


def grammar(lines: list[tuple[str, str]]) -> str:
    body = ' "\\n" '.join(f'"{lab}: " {kind}' for lab, kind in lines)
    return (f'root ::= pre {body} "\\n"?\n'
            'pre ::= ([^\\n]* "\\n")*\n'
            f'int ::= {VALUE["int"][1]}\n'
            f'line ::= {VALUE["line"][1]}\n')


def conforms(content: str | None, lines: list[tuple[str, str]]) -> bool:
    """Whether a reply already satisfies the grammar (trailing whitespace ignored)."""
    tail = "\n".join(f"{re.escape(lab)}: {VALUE[kind][0]}" for lab, kind in lines)
    return re.fullmatch(r"(?:[^\n]*\n)*" + tail + r"\n?", (content or "").rstrip()) is not None


def fields(spec: dict, lines: list[tuple[str, str]]) -> dict:
    """Request fields that enforce the answer lines ({} when the config cannot or the task has none)."""
    return {"grammar": grammar(lines)} if lines and enforces(spec) else {}


def task_goldens(root, tv) -> dict:
    """{label: accepted answer(s)} of a task version: its golden, or the answer key of a harness task."""
    spec = json.loads(tv["spec"])
    if spec.get("harness"):
        from . import harness
        return harness.answer_key(root, spec)
    golden = json.loads(tv["golden"]) if tv["golden"] else None
    return {lab: golden for lab in answer_labels(tv["prompt"])}


def for_task(root, spec: dict, tv) -> dict:
    return fields(spec, shape(tv["prompt"], task_goldens(root, tv)))


def sent_grammar(request: dict) -> str | None:
    return request.get("grammar") or (request.get("request_extra") or {}).get("grammar")


def classify(config_spec: dict, lines, sample) -> str | None:
    if not lines:
        return None
    if not enforces(config_spec):
        return "unenforced"
    if sent_grammar(json.loads(sample["request"] or "{}")) == grammar(lines):
        return "enforced"
    if conforms(sample["content"], lines):
        return "conforms"
    if sample["finish_reason"] in ("length", "reply hit token limit"):
        return "capped"
    return "stale"


def mark(con, root, quiet=False) -> dict:
    """Refresh sample.structured for every ok answer of a current task version. Returns {config: {state: n}}."""
    lines_of, out = {}, {}
    rows = con.execute("SELECT s.id, s.request, s.content, s.finish_reason, s.structured, s.task_version_id,"
                       " c.name AS config, cv.spec AS cspec FROM sample s " + "JOIN config_version cv ON cv.id = s.config_version_id JOIN config c ON c.id = cv.config_id"
                       " JOIN task_version tv ON tv.id = s.task_version_id WHERE s.status = 'ok' AND tv.is_current = 1"
                       ).fetchall()
    for s in rows:
        if s["task_version_id"] not in lines_of:
            tv = con.execute("SELECT * FROM task_version WHERE id=?", (s["task_version_id"],)).fetchone()
            lines_of[s["task_version_id"]] = shape(tv["prompt"], task_goldens(root, tv))
        state = classify(json.loads(s["cspec"]), lines_of[s["task_version_id"]], s)
        if state != s["structured"]:
            con.execute("UPDATE sample SET structured=? WHERE id=?", (state, s["id"]))
        if state:
            c = out.setdefault(s["config"], {})
            c[state] = c.get(state, 0) + 1
    con.commit()
    if not quiet:
        for cfg, c in sorted(out.items()):
            print(f"{cfg:48} " + "  ".join(f"{k} {c[k]}" for k in (*KEEP, "stale") if c.get(k)))
    return out


def stale_sample(con, tv_id, config_version_id, params_hash, rep):
    return con.execute("SELECT id FROM sample WHERE task_version_id=? AND config_version_id=? AND params_hash=? AND rep=?"
                       " AND status='ok' AND structured='stale'", (tv_id, config_version_id, params_hash, rep)).fetchone()


def insert_replacing(con, row: dict) -> int:
    """Insert a new sample; when it is ok and replaces a stale answer, that answer becomes 'superseded' (kept)."""
    old = None
    if row.get("status") == "ok":
        old = stale_sample(con, row["task_version_id"], row["config_version_id"], row["params_hash"], row["rep"])
        if old:   # free the (task, config version, params, rep) slot of ok answers first: it is unique
            con.execute("UPDATE sample SET status='superseded' WHERE id=?", (old["id"],))
    cur = con.execute(f"INSERT INTO sample({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    if row.get("status") == "ok":   # the same answer made by an older version of this config: replaced now
        for o in con.execute(
                "SELECT s.id, cv.version FROM sample s JOIN config_version cv ON cv.id = s.config_version_id"
                " LEFT JOIN config_version_info ci ON ci.config_version_id = cv.id"
                " WHERE cv.config_id = (SELECT config_id FROM config_version WHERE id = ?) AND cv.id <> ?"
                " AND s.status = 'ok' AND s.task_version_id = ? AND s.params_hash = ? AND s.rep = ?"
                " AND COALESCE(cv.is_current, 1) = 0 AND COALESCE(ci.imported, 0) = 0",
                (row["config_version_id"], row["config_version_id"], row["task_version_id"], row["params_hash"],
                 row["rep"])).fetchall():
            new_v = con.execute("SELECT version FROM config_version WHERE id=?", (row["config_version_id"],)).fetchone()[0]
            con.execute("UPDATE sample SET status='superseded', error=? WHERE id=?",
                        (f"superseded by sample {cur.lastrowid}: config v{o['version']} -> v{new_v}", o["id"]))
    if old:
        con.execute("UPDATE sample SET error=? WHERE id=?",
                    (f"superseded by sample {cur.lastrowid}: answer format now enforced (structured output)", old["id"]))
    con.commit()
    return cur.lastrowid


def status(con, root):
    """`evalkit structured`: refresh the states, show them per config and what a rerun of the stale answers costs."""
    print("answers on tasks with answer lines, by state (see evalkit/structured.py):")
    mark(con, root)
    rows = con.execute("SELECT c.name AS config, tv.task_id, s.rep, s.wall_s, s.gen_tokens FROM sample s"
                       " JOIN config_version cv ON cv.id = s.config_version_id JOIN config c ON c.id = cv.config_id JOIN task_version tv ON tv.id = s.task_version_id"
                       " WHERE s.status='ok' AND s.structured='stale' ORDER BY c.name, tv.task_id, s.rep").fetchall()
    if not rows:
        print("\nno stale answers: nothing to rerun")
        return
    print("\nstale answers (rerun by any run of a suite that contains them, e.g. `evalkit run -s exact-answers -c <config>`):")
    by = {}
    for r in rows:
        by.setdefault(r["config"], []).append(r)
    for cfg, rs in by.items():
        mins = sum(r["wall_s"] or 0 for r in rs) / 60
        print(f"  {cfg}: {len(rs)} answers, about {mins:.0f} min of generation at their old length (+ model load)")
        for r in rs:
            print(f"      {r['task_id']} rep {r['rep']}  ({r['gen_tokens']} tokens, {r['wall_s'] or 0:.0f} s)")
