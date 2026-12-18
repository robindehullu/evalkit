"""Reduce QEngine's teacher-forced rows while they are written. flash_run_q35 with FLASH_TF writes, position after
position, the log-softmax of the whole vocabulary (float32) to FLASH_TF_OUT: about 1 MB a position. QEngine's adapter
(evalkit/engines/qengine.py) makes that a named pipe and runs this program with QEngine's own Python to read it,
keeping per position only the log p of the real next token and the most likely tokens, so the rows never reach a disk.

  python -I qengine_rows.py <pipe> <vocabulary size> <top> <targets: a file of comma-separated ids> <out>

<out> gets a line per position: `<log p> <id>:<log p> ...`, most likely first. Exit 3 when the pipe holds another
number of rows than there are targets. It uses numpy when it is there (QEngine's environment has it), plain Python
otherwise (slow: for small vocabularies, as in evalkit's tests). It imports nothing of evalkit's."""
import heapq
import sys
from array import array


def read_row(f, buf: bytearray) -> int:
    """Fill buf from the pipe; the bytes read (fewer only at its end)."""
    view, got = memoryview(buf), 0
    while got < len(buf):
        n = f.readinto(view[got:])
        if not n:
            break
        got += n
    return got


def main(pipe, vocab, top, targets, out) -> int:
    vocab, top = int(vocab), int(top)
    with open(targets) as f:
        targets = [int(x) for x in f.read().split(",") if x]
    k = min(top, vocab)
    try:
        import numpy as np
    except ImportError:
        np = None
    buf, n = bytearray(4 * vocab), 0
    with open(pipe, "rb", buffering=0) as f, open(out, "w") as w:
        while got := read_row(f, buf):
            if got < len(buf) or n == len(targets):
                print(f"the rows do not match the {len(targets)} positions asked for (row {n + 1})", file=sys.stderr)
                return 3
            if np is not None:
                row = np.frombuffer(buf, dtype="<f4")
                idx = np.argpartition(-row, k - 1)[:k]
                best, lp = zip(idx.tolist(), row[idx].tolist()), float(row[targets[n]])
            else:
                row = array("f")
                row.frombytes(buf)
                best, lp = heapq.nlargest(k, enumerate(row), key=lambda x: x[1]), row[targets[n]]
            best = sorted(best, key=lambda x: (-x[1], x[0]))
            w.write(f"{lp:.5f} " + " ".join(f"{i}:{v:.5f}" for i, v in best) + "\n")
            n += 1
    if n != len(targets):
        print(f"{n} rows for {len(targets)} positions", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
