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

Which configs: on by default for every engine that takes such a grammar (Engine.answer_grammar: llama-server, and
external, which here is always llama.cpp). Off for the others (they may ignore an unknown `grammar` field silently) and
for imported answers. A config can opt out with `structured_output: false`.

Each answer on a constrained task carries `sample.structured`: the runner sets it when it stores the answer
(classify), and mark() refreshes it for every answer when the rules or the answer keys change (part of `evalkit
sync`). `evalkit structured` shows the states as stored and changes nothing:
  enforced   sent with the current grammar
  conforms   made without the grammar, but already ends exactly as the grammar requires, so the grammar would not have
             changed it: kept as it is
  capped     made without the grammar and cut off by the token limit; the grammar adds no tokens, so it would have been
             cut off too: kept as it is
  stale      made without the grammar (or with an older one) and breaks the format: possibly different with the grammar.
             It is out of date (fact_answer.outdated_format) and still counts in reports until a run replaces it;
             any run of a suite containing it does (the to_run view).
  unenforced the config cannot enforce structured output (imported answers, an engine without grammars): kept as it is
NULL means the task has no answer lines. A replaced stale answer keeps its row, with superseded_by set to the
answer that replaced it.
"""
import json
import re

from . import engines

LINE = re.compile(r"^(ANSWER\d*):\s*<value>\s*$")
VALUE = {"int": ("-?[0-9]+", '"-"? [0-9]+'), "line": ("[^\n]+", "[^\\n]+")}   # kind -> (python regex, GBNF)
KEEP = ("enforced", "conforms", "capped", "unenforced")


def enforces(spec: dict) -> bool:
    """Whether answers of this config get the grammar (spec: a resolved config spec or a stored config.spec)."""
    if spec.get("structured_output") is False:
        return False
    eng = engines.find(spec)
    return bool(eng and eng.answer_grammar)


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


def value_kind(expected) -> str:
    """'int' when every accepted answer is an integer, else 'line'."""
    vals = expected if isinstance(expected, list) else [expected]
    return "int" if vals and all(_is_int(v) for v in vals) else "line"


def shape(prompt: str | None, expected: dict) -> list[tuple[str, str]]:
    """[(label, kind), ...] of the answer lines a prompt asks for. expected: {label: accepted answer(s)}."""
    return [(lab, value_kind(expected.get(lab))) for lab in answer_labels(prompt)]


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


def task_expected(root, tv) -> dict:
    """{label: accepted answer(s)} of a task version: its `expected`, or the answer key of a harness task."""
    spec = json.loads(tv["spec"])
    if spec.get("harness"):
        from . import harness
        return harness.answer_key(root, spec)
    expected = None if tv["expected"] is None else json.loads(tv["expected"])
    return {lab: expected for lab in answer_labels(tv["prompt"])}


def for_task(root, spec: dict, tv) -> dict:
    return fields(spec, shape(tv["prompt"], task_expected(root, tv)))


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


def state(root, config_spec: dict, tv, row: dict) -> str | None:
    """sample.structured of an answer the runner is about to store (row: its sample columns), as mark() sets it. A
    failed request has no reply to classify: it records whether the request carried the grammar."""
    request = json.loads(row.get("request") or "{}")
    if row.get("status") != "ok":
        return "enforced" if sent_grammar(request) else None
    lines = shape(tv["prompt"], task_expected(root, tv))
    return classify(config_spec, lines, {"request": row.get("request"), "content": row.get("content"),
                                         "finish_reason": row.get("finish_reason")})


def mark(con, root, quiet=False) -> dict:
    """Refresh sample.structured for every valid answer of a current task version (part of `evalkit sync`). Returns
    {config: {state: n}}."""
    lines_of = {}
    rows = con.execute("SELECT s.id, s.request, s.content, s.finish_reason, s.structured, s.task_version_id,"
                       " cv.spec AS cspec FROM answer_state a JOIN sample s ON s.id = a.sample_id"
                       " JOIN config_version cv ON cv.id = s.config_version_id"
                       " WHERE a.valid AND NOT a.outdated_task").fetchall()
    for s in rows:
        if s["task_version_id"] not in lines_of:
            tv = con.execute("SELECT * FROM task_version WHERE id=?", (s["task_version_id"],)).fetchone()
            lines_of[s["task_version_id"]] = shape(tv["prompt"], task_expected(root, tv))
        state = classify(json.loads(s["cspec"]), lines_of[s["task_version_id"]], s)
        if state != s["structured"]:
            con.execute("UPDATE sample SET structured=? WHERE id=?", (state, s["id"]))
    con.commit()
    out = counts(con)
    if not quiet:
        show(out)
    return out


def counts(con) -> dict:
    """{config: {state: n}} of the valid answers of current task versions, as stored. Reads only."""
    out = {}
    for r in con.execute("SELECT a.config, a.structured, COUNT(*) AS n FROM answer_state a"
                         " WHERE a.valid AND NOT a.outdated_task AND a.structured IS NOT NULL"
                         " GROUP BY a.config, a.structured"):
        out.setdefault(r["config"], {})[r["structured"]] = r["n"]
    return out


def show(out: dict):
    for cfg, c in sorted(out.items()):
        print(f"{cfg:48} " + "  ".join(f"{k} {c[k]}" for k in (*KEEP, "stale") if c.get(k)))


def stale_sample(con, tv_id, config_version_id, params_hash, rep):
    return con.execute("SELECT sample_id AS id FROM answer_state WHERE task_version_id=? AND config_version_id=?"
                       " AND params_hash=? AND rep=? AND valid AND outdated_format",
                       (tv_id, config_version_id, params_hash, rep)).fetchone()


def insert_replacing(con, row: dict) -> int:
    """Insert a new answer. When it is ok it replaces (sample.superseded_by) the same answer by this config version
    in the answer format that is now out of date, and the same answer by an older, not imported version of the
    config. Replaced answers keep their rows. All of it or nothing: a failed insert replaces nothing.

    It takes the write lock before it reads (BEGIN IMMEDIATE). Under WAL, a transaction that read first cannot upgrade
    to a write once another connection (the queue, the dashboard) has committed: SQLite answers "database is locked"
    at once, without waiting for the busy timeout, and the answer would be lost."""
    con.commit()
    con.execute("BEGIN IMMEDIATE")
    try:
        old = None
        if row.get("status") == "ok":
            old = stale_sample(con, row["task_version_id"], row["config_version_id"], row["params_hash"], row["rep"])
            if old:   # leave the unique slot of counting answers first: it points at itself until the new one exists
                con.execute("UPDATE sample SET superseded_by = id WHERE id=?", (old["id"],))
        new = con.execute(f"INSERT INTO sample({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                          list(row.values())).lastrowid
        if row.get("status") == "ok":
            replaced = [r[0] for r in con.execute(
                "SELECT sample_id FROM answer_state WHERE config_id = (SELECT config_id FROM config_version"
                " WHERE id = ?) AND valid AND outdated_config AND task_version_id = ? AND params_hash = ? AND rep = ?",
                (row["config_version_id"], row["task_version_id"], row["params_hash"], row["rep"]))]
            replaced += [old["id"]] if old else []
            con.executemany("UPDATE sample SET superseded_by=? WHERE id=?", [(new, i) for i in replaced])
    except BaseException:
        con.rollback()
        raise
    con.commit()
    return new


def status(con, root):
    """`evalkit structured`: the states per config as stored, and what a rerun of the stale answers costs. Reads only;
    `evalkit sync` refreshes the states."""
    from . import sync
    due = sync.due(con, root)
    if due:
        print(f"note: a sync is due ({', '.join(due)} changed): these are the states as of the last sync;"
              " `evalkit sync` refreshes them\n")
    print("answers on tasks with answer lines, by state (see evalkit/structured.py):")
    show(counts(con))
    rows = con.execute("SELECT a.config, a.task_id, a.rep, s.wall_s, s.gen_tokens FROM answer_state a"
                       " JOIN sample s ON s.id = a.sample_id WHERE a.valid AND a.outdated_format"
                       " ORDER BY a.config, a.task_id, a.rep").fetchall()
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
