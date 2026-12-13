"""Round 3 single-shot and long-context tasks."""
import random, re

# ---------- literal_eval clone, graded against ast.literal_eval ----------
LIT_INPUTS = [
 "0", "42", "-7", "+7", "00", "1_000_000", "0x1F", "0XfF", "-0x10", "0o17", "0O7", "0b1011", "0B1", "0x_ff", "0b_1_0",
 "3.14", "-0.0", "1.", "0.5e-3", ".5", "1e10", "1E+5", "1_0.0_1e1_0", "2j", "-2.5j", "1+2j", "-1-2j", "1.5e3-0.5j", "+1+1J", "0x10+1j",
 "-0j", "1j+1", "-(4)", "-(-4)", "--1", "-True", "not True",
 "True", "False", "None", "...",
 "'abc'", '"abc"', "''", "'it' 's'", "'a\\nb\\tc'", "'\\\\'", "'\\''", '"\\""', "'\\x41\\x42'", "'\\u00e9'", "'\\U0001F600'",
 "'\\N{GREEK SMALL LETTER ALPHA}'", "'\\101\\0'", "'\\q'", "'a\\\nb'", "'''multi\nline'''", '"""x"y"""', "r'\\n\\d'", "R'raw'",
 "u'unicode'", "b'bytes'", "b'\\x00\\xff'", "rb'\\x'", "Br'q'", "b'\\u0041'", "'a' \"b\" '''c'''", "b'a' b'b'", "('a'\n 'b')",
 "'é'", "'\\N{NOT A REAL NAME}'", "'\\x4'", "'\\u12'", "b'é'", "'a' b'b'", "f'x'", "'abc", "''' open",
 "()", "(1,)", "(1)", "((1, 2), [3, {4: 5}])", "[]", "[1, 2, 3,]", "[1, [2, [3, [4]]]]", "{}", "{'a': 1, 'b': [1, 2]}",
 "{'a': 1, 'a': 2}", "{1, 2, 3}", "{(1, 2), 'x'}", "set()", "[\n 1,  # one\n 2\n]", "  [1, 2]", "\t(3,)", "{1: {2: {3: ()}}}",
 "[-1, +2, -3.5]", "1 # comment", "1\n", "\n1", "(\n)", "[1,\n]",
 "", "   ", "#only", "[1, 2][0]", "x", "1 + 2", "2 * 3", "[1, 2", "{1: 2, 3}", "01", "1__0", "0x", "1e", "0b2", "1_",
 "set([1])", "frozenset()", "(1 2)", "[1,,2]", "{,}", "-'a'", "1;2", "lambda: 1", "__import__('os')", "[*()]", "{**{}}",
 "1 if 1 else 2", "(1,) + (2,)", "{'a': 1,}", "[1][", "1 2",
]
LIT_PRE = r'''from solution import *
import ast, warnings
warnings.simplefilter("ignore")
def _same(a, b):
    if type(a) is not type(b): return False
    if isinstance(a, (float, complex)): return repr(a) == repr(b)
    if isinstance(a, (list, tuple)): return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict): return len(a) == len(b) and all(_same(k1, k2) and _same(v1, v2) for (k1, v1), (k2, v2) in zip(a.items(), b.items()))
    if isinstance(a, (set, frozenset)): return sorted(map(repr, a)) == sorted(map(repr, b))
    return a == b
def chk(s):
    try:
        w = ast.literal_eval(s); bad = False
    except Exception:
        bad = True
    if bad:
        try:
            v = literal_eval(s)
        except (ValueError, SyntaxError):
            return
        raise AssertionError("accepted %r and returned %r" % (s, v))
    v = literal_eval(s)
    assert _same(v, w), "%r: got %r, want %r" % (s, v, w)
'''
LIT_CASES = []
for i in range(0, len(LIT_INPUTS), 4):
    chunk = LIT_INPUTS[i:i + 4]
    LIT_CASES.append(("inputs %d-%d" % (i, i + len(chunk) - 1), "\n".join("chk(%r)" % s for s in chunk)))
LIT_REF = "from ast import literal_eval\n"
LIT_PROMPT = ("Write literal_eval(s), which behaves exactly like Python 3.12's ast.literal_eval(s) when given a string: the same result, "
    "with the same types, for every input that ast.literal_eval accepts, and ValueError or SyntaxError for every input it rejects. "
    "This covers ints in every base with underscores, floats, imaginary numbers and complex numbers written as a real number plus or "
    "minus an imaginary one, unary signs, strings and bytes with every prefix, quote style and escape sequence (including \\N{...}), "
    "implicit concatenation of adjacent literals, tuples, lists, dicts, sets, set(), True, False, None and Ellipsis, and comments, "
    "newlines and trailing commas where Python allows them. Leading spaces and tabs are ignored, as in ast.literal_eval. "
    "Do not use the ast module, compile, eval or exec.")

# ---------- strings avoiding forbidden substrings ----------
FORB_REF = r'''
from collections import deque
M = 10**9 + 7
def count_avoiding(alphabet, forbidden, n):
    goto = [{}]; bad = [False]
    for w in forbidden:
        s = 0
        for ch in w:
            if ch not in goto[s]:
                goto.append({}); bad.append(False); goto[s][ch] = len(goto) - 1
            s = goto[s][ch]
        bad[s] = True
    fail = [0] * len(goto); delta = [dict() for _ in goto]; q = deque()
    for ch in alphabet:
        t = goto[0].get(ch)
        if t is None: delta[0][ch] = 0
        else: delta[0][ch] = t; q.append(t)
    while q:
        s = q.popleft()
        bad[s] = bad[s] or bad[fail[s]]
        for ch in alphabet:
            t = goto[s].get(ch)
            if t is None: delta[s][ch] = delta[fail[s]][ch]
            else: fail[t] = delta[fail[s]][ch]; delta[s][ch] = t; q.append(t)
    good = [s for s in range(len(goto)) if not bad[s]]
    if not good or good[0] != 0: return 1 if n == 0 else 0
    idx = {s: i for i, s in enumerate(good)}; k = len(good)
    T = [[0] * k for _ in range(k)]
    for s in good:
        for ch in alphabet:
            t = delta[s][ch]
            if not bad[t]: T[idx[s]][idx[t]] += 1
    v = [0] * k; v[0] = 1
    def mul(A, B):
        C = [[0] * k for _ in range(k)]
        for i in range(k):
            Ai, Ci = A[i], C[i]
            for j2 in range(k):
                a = Ai[j2]
                if a:
                    Bj = B[j2]
                    for j in range(k):
                        if Bj[j]: Ci[j] += a * Bj[j]
            for j in range(k): Ci[j] %= M
        return C
    e = n
    while e:
        if e & 1:
            v = [sum(v[i] * T[i][j] for i in range(k)) % M for j in range(k)]
        e >>= 1
        if e: T = mul(T, T)
    return sum(v) % M
'''
FORB_INPUTS = [
 ("ab", [], 5), ("ab", ["aa"], 10), ("ab", ["b"], 7), ("abc", ["ab", "bc", "ca"], 8), ("ab", ["aab", "b"], 6),
 ("ab", ["aba", "bab"], 9), ("abcd", ["abc", "bcd", "dd", "a"], 0), ("ab", ["abab", "bb", "abab"], 12),
 ("ab", ["a", "b"], 3), ("ab", ["a", "b"], 0), ("abc", ["bab", "ab", "cbc", "acca"], 9), ("a", ["aa"], 1),
 ("ab", ["aa"], 10**18), ("abc", ["aba", "cc", "bcb", "acab"], 10**18 - 1),
 ("abcd", ["abcd", "dcba", "aa", "bdb", "cac", "ddd", "abab", "ba"], 123456789123456789),
 ("ab", ["aabab", "babba", "abbab", "bbbbb", "aaaaa", "baaba", "ababb", "bbaab"], 10**18),
 ("a", [], 10**18), ("a", ["aa"], 10**18), ("abcd", [], 10**18), ("bca", ["a", "aa", "cab"], 999999999999),
]
FORB_PROMPT = ("Write count_avoiding(alphabet, forbidden, n), which returns the number of strings of length n over the characters of "
    "alphabet (a string of 1 to 4 distinct characters) that contain none of the strings in forbidden as a contiguous substring, "
    "modulo 1000000007. forbidden is a list of 0 to 8 non-empty strings over the alphabet, each at most 5 characters long; entries may "
    "repeat or contain one another. 0 <= n <= 10**18, and for n = 0 the empty string counts once. Each call must finish within a few "
    "seconds in pure Python.")

def forb_cases():
    ns = {}; exec(FORB_REF, ns); f = ns["count_avoiding"]
    return [("count %d" % i, "assert count_avoiding(%r, %r, %d) == %d" % (a, fb, n, f(a, fb, n))) for i, (a, fb, n) in enumerate(FORB_INPUTS)]

def brute(alphabet, forbidden, n):
    import itertools
    return sum(1 for t in itertools.product(alphabet, repeat=n) if not any(w in "".join(t) for w in forbidden))

# ---------- long document with harder questions ----------
LONG_N = 2000
def long_doc():
    r = random.Random(4242)
    towns = ["Harlow", "Brenna", "Sallow", "Kettering", "Vossen", "Maren", "Tolland", "Ibsley"]
    regions = ["Ardis", "Belmar", "Corvane", "Dunmere", "Ethel"]
    lines = []
    for _ in range(LONG_N):
        k = r.randint(0, 4)
        if k == 0: lines.append(f"The {r.choice(towns)} depot stores {r.randint(10, 900)} units of item K-{r.randint(1000, 4999)}.")
        elif k == 1: lines.append(f"Item K-{r.randint(1000, 4999)} is supplied by vendor V-{r.randint(100, 699)}.")
        elif k == 2: lines.append(f"Vendor V-{r.randint(100, 699)} is based in {r.choice(towns)}.")
        elif k == 3: lines.append(f"The monthly quota for region {r.choice(regions)} district {r.randint(1, 40)} is {r.randint(5, 95)} units.")
        else: lines.append(f"The town of {r.choice(towns)} lies in region {r.choice(regions)}.")
    plant = {
     90: "The Harlow depot stores 120 units of item K-5151.",
     640: "The Maren depot stores 75 units of item K-5151.",
     1310: "The Tolland depot stores 300 units of item K-5151.",
     1720: "Correction: the Maren depot's stock of item K-5151 is 95 units, replacing the earlier figure.",
     980: "The Vossen depot stores 400 units of item K-5115.",
     205: "Item K-6262 is supplied by vendor V-7272.",
     1450: "Vendor V-7272 is based in Orsk.",
     530: "The town of Orsk lies in region Tavi.",
     1105: "The town of Orvik lies in region Belmar.",
     760: "Vendor V-7227 is based in Orvik.",
     300: "The monthly quota for region Tavi district 7 is 40 units.",
     1200: "Amendment: the monthly quota for region Tavi district 7 is changed to 88 units, replacing the earlier figure.",
     1890: "Amendment: the earlier change to the monthly quota for region Tavi district 7 is revoked, so the original figure applies again.",
     150: "The Brenna depot stores 60 units of item K-8383.",
     1530: "All units of item K-8383 were moved from the Brenna depot to the Ibsley depot.",
     44: "Vendor V-7474 is based in Pellam.",
     377: "Item K-9001 is supplied by vendor V-7474.",
     812: "Item K-9002 is supplied by vendor V-7474.",
     1266: "Vendor V-7474 must report its stock levels every quarter.",
     1977: "Item K-9003 is supplied by vendor V-7474.",
     600: "Item K-9004 is supplied by vendor V-7447.",
     1640: "Vendor V-7447 is based in Pellam.",
     260: "Item K-9101 is supplied by vendor V-7676.",
     1010: "Item K-9102 is supplied by vendor V-7676.",
     1380: "Item K-9103 is supplied by vendor V-7676.",
     470: "The Kettering depot stores 55 units of item K-9101.",
     1810: "The Sallow depot stores 12 units of item K-9103.",
    }
    for i, l in plant.items(): lines[i] = l
    doc = "\n".join(f"C{i:04d}: {l}" for i, l in enumerate(lines))
    return ("Read the contract below and answer from it alone. Each line is one clause, labelled C0000 onward. Later clauses that correct, amend, revoke or move something take precedence.\n\n" + doc +
        "\n\nQuestions:\n"
        "1. How many units of item K-5151 are stored across all depots together?\n"
        "2. In which region lies the town where the vendor of item K-6262 is based?\n"
        "3. What is the current monthly quota for region Tavi district 7?\n"
        "4. Which depot currently holds item K-8383?\n"
        "5. How many clauses mention vendor V-7474?\n"
        "6. Vendor V-7676 supplies three items. Which of them is not stored in any depot?\n\n"
        "End your reply with exactly six lines, using digits for numbers and only the name or ID otherwise:\n"
        "ANSWER1: <value>\nANSWER2: <value>\nANSWER3: <value>\nANSWER4: <value>\nANSWER5: <value>\nANSWER6: <value>")

LONG_KEY = {"1": "515", "2": "Tavi", "3": "40", "4": "Ibsley", "5": "5", "6": "K-9102"}
def _norm(x):
    x = re.sub(r"\b(the|depot|units?|region|town|of|item|clauses?)\b", " ", x.lower())
    return re.sub(r"[^a-z0-9-]", "", x)
def grade_long(content):
    out = []
    for k, v in LONG_KEY.items():
        m = re.findall(rf"ANSWER{k}:\s*(.+)", content or "")
        got = m[-1].strip() if m else None
        out.append([f"question {k}", bool(got) and _norm(got) == _norm(v), str(got)[:60]])
    return out
