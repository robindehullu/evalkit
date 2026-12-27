"""Structured output: enforce a task's answer format at decoding time, by default, wherever the server can.

A task whose prompt ends with lines of the form `ANSWER: <value>` (or `ANSWER1: <value>` ... `ANSWERn: <value>`)
expects its reply to end with exactly those lines. Every config that can enforce that sends such tasks a llama.cpp
GBNF grammar, so the reply cannot end any other way:

- free text first (the working the prompt asks for), then the answer lines, then the end of the reply;
- a value is an integer (`-?[0-9]+`, no units, commas or markdown) when every accepted answer is an integer,
  otherwise any text on one line;
- an answer line may be bold as a whole, `**ANSWER: 617**`: models that write markdown do it, and the graders read it;
- this holds from the moment a line starts with an answer label, also in the free text. Were `ANSWER1: 617 units` free
  text, the reply could not end after it: the model has given its answer, and all that is left to it is to start over,
  up to the token limit. A model may still correct itself with a later answer line.

Thinking: vLLM applies the grammar after it, llama.cpp to every token, the thinking too (its way to leave the thinking out,
`grammar_lazy`, is not open to chat requests). So the end of the thinking (THINK_ENDS) ends a line as a newline does: a
model may write its answer line right behind the tag. Were `Done.</think>ANSWER: 20` one line of free text, the reply could not end
after it either. What llama.cpp still holds the thinking to: a line that starts with an answer label has a value of its form.

Not constrained: tasks without answer lines. That includes every format task (instructions.*: JSON keys, acrostics,
word counts), whose format is what they measure, and coding tasks (one python block).

Which configs: on by default for every engine that enforces such a grammar, with the request fields it names
(Engine.grammar_fields: llama-server, and external, which here is always llama.cpp). Off for the others (they may
ignore an unknown `grammar` field silently).
A config can opt out with `structured_output: false`.
"""
import json
import re

from . import engines

LINE = re.compile(r"^(ANSWER\d*):\s*<value>\s*$")
THINK_ENDS = ("</think>", "<channel|>")   # as the models on llama.cpp write them; "<" only as the first character
VALUE = {"int": ("-?[0-9]+", '"-"? [0-9]+'), "line": ("[^\n]+", "[^\\n]+")}   # kind -> (python regex, GBNF)


def enforces(spec: dict) -> bool:
    """Whether answers of this config get the grammar (spec: a resolved config spec or a stored config.spec)."""
    return bool(fields(spec, [("ANSWER", "line")]))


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


def _other_line(labels: list[str]) -> str:
    """GBNF for a line (without its end) that does not start with one of `labels` and a colon, bold or not, and holds
    no THINK_ENDS."""
    words = [f"{bold}{lab}:" for lab in labels for bold in ("", "**")]

    def after(prefix: str) -> str:
        nexts = sorted({w[len(prefix)] for w in words if w.startswith(prefix)})
        ways = [f"[^{''.join(nexts)}<\\n] text", "tagged"]
        ways += [f'"{c}" {after(prefix + c)}' for c in nexts if prefix + c not in words]
        return f"({' | '.join(ways)})?"

    return after("")


def _text_rules() -> str:
    """GBNF rules for text on one line without THINK_ENDS: `text` is any, `tagged` starts with "<". After a "<" comes
    the start of a tag (`part`), and then a character that does not go on with it (`leave`), another "<" or the end."""
    parts = sorted({end[1:n] for end in THINK_ENDS for n in range(1, len(end))})   # "" is one
    leave = []
    for part in parts:
        nexts = sorted({end[len(part) + 1] for end in THINK_ENDS if end[1:].startswith(part)})
        leave.append((f'"{part}" ' if part else "") + f"[^{''.join(nexts)}<\\n]")
    return ('text ::= ([^<\\n] | open leave)* (open part?)?\n'
            'tagged ::= open (leave text | part?)\n'
            'open ::= "<" (part? "<")*\n'
            f'part ::= {" | ".join(f'"{part}"' for part in parts if part)}\n'
            f'leave ::= {" | ".join(leave)}\n')


def grammar(lines: list[tuple[str, str]]) -> str:
    # a bold value that is free text needs no closing `**` of its own: `line` takes it
    given = [f'("{lab}: " {kind} | "**{lab}: " {kind}{' "**"' if kind == "int" else ""})' for lab, kind in lines]
    ends = " | ".join(f'"{end}"' for end in ("\\n", *THINK_ENDS))
    return (f'root ::= pre {" gap ".join(given)} "\\n"?\n'
            f'pre ::= ((given | other) ({ends}))*\n'
            f'given ::= {" | ".join(given)}\n'
            f'other ::= {_other_line([lab for lab, _ in lines])}\n'
            f'{_text_rules()}'
            'gap ::= "\\n" "\\n"*\n'
            f'int ::= {VALUE["int"][1]}\n'
            f'line ::= {VALUE["line"][1]}\n')


def fields(spec: dict, lines: list[tuple[str, str]]) -> dict:
    """Request fields that enforce the answer lines ({} when the config cannot or the task has none)."""
    eng = engines.find(spec)
    if not lines or eng is None or spec.get("structured_output") is False:
        return {}
    return eng.grammar_fields(grammar(lines))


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


def insert_replacing(con, row: dict) -> int:
    """Insert a new answer. When it is ok it replaces (sample.superseded_by) the same answer by an older, not
    imported version of the config. Replaced answers keep their rows. All of it or nothing: a failed insert
    replaces nothing.

    It takes the write lock before it reads (BEGIN IMMEDIATE). Under WAL, a transaction that read first cannot upgrade
    to a write once another connection (the queue, the dashboard) has committed: SQLite answers "database is locked"
    at once, without waiting for the busy timeout, and the answer would be lost."""
    con.commit()
    con.execute("BEGIN IMMEDIATE")
    try:
        new = con.execute(f"INSERT INTO sample({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                          list(row.values())).lastrowid
        if row.get("status") == "ok":
            replaced = [r[0] for r in con.execute(
                "SELECT sample_id FROM answer_state WHERE config_id = (SELECT config_id FROM config_version"
                " WHERE id = ?) AND valid AND outdated_config AND task_version_id = ? AND params_hash = ? AND rep = ?",
                (row["config_version_id"], row["task_version_id"], row["params_hash"], row["rep"]))]
            con.executemany("UPDATE sample SET superseded_by=? WHERE id=?", [(new, i) for i in replaced])
    except BaseException:
        con.rollback()
        raise
    con.commit()
    return new
