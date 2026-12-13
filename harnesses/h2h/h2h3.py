#!/usr/bin/env python3
"""Round 3: harder tasks, bigger budgets, the same 65K context window for every model.
Modes: selftest | tokens | smoke MODEL | run [models] | report
Reuses round 2's allow-list, sandbox limits and tool loop. Results: ~/bench/llm-eval/round3.jsonl"""
import json, os, re, shutil, sys, tempfile, time, urllib.error, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import h2h2 as R2
import tasks3_sheet as SH, tasks3_sql as SQ, tasks3_misc as MI

RES = os.environ.get("H2H3_RES") or os.path.join(HERE, "round3.jsonl")
BASE = os.environ.get("H2H3_BASE", "http://localhost:8080")
TOKEN_PREFIX = None       # PATCH 2: evalkit sets "" for a llama-server it runs itself (no /upstream/)
MODELS = ["gemma-4-26b", "nemotron-3.5-bolt", "qwen3.8-27b", "qwen3.8-flash-next"]  # flash-next added 2026-11-14
REPS = 2
CTX = int(os.environ.get("H2H3_CTX", 65536))             # Qwen and Nemotron are served with 65K; Gemma has 131K but gets the same window here
SAFETY = 768             # tokens kept free below CTX (tool schemas are counted separately)
SINGLE_TOKENS = 64000    # per single-shot reply, same as the other session's 64K rerun
AGENT_REPLY = 48000      # per agent reply
AGENT_TOKENS = 250000    # generated tokens per agent run
AGENT_TURNS = 80
AGENT_WALL = 3600
MIN_ROOM = 16000         # compact the agent history when less than this is left for a reply
TOOL_TOKENS = 1200       # rough size of the tool schemas, which /apply-template does not include
CPU = {"s_forbidden": 240, "s_tilings": 240}

# ---------- sandboxed execution, as in round 2 but with a per-task CPU limit ----------
def run_py(script, cwd, timeout, cpu):
    import resource, subprocess
    def lim():
        resource.setrlimit(resource.RLIMIT_AS, (3 << 30, 3 << 30))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, 1 << 20))
    try:
        r = subprocess.run(["/usr/bin/python3", script], capture_output=True, text=True, timeout=timeout, cwd=cwd,
                           env={"PATH": "/usr/bin", "PYTHONDONTWRITEBYTECODE": "1"}, preexec_fn=lim, stdin=subprocess.DEVNULL)
        return r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return "", "timed out"

def hidden(d, task):
    with open(os.path.join(d, "_hidden.py"), "w") as f:
        f.write(R2.HARNESS % (repr(task["cases"]), repr(task.get("pre", "")), task.get("case_time", 10)))
    cpu = CPU.get(task["id"], 120)
    so, se = run_py("_hidden.py", d, timeout=cpu + 20, cpu=cpu)
    m = re.search(r"@@RESULT@@(.*)", so)
    if not m: return [], "harness crashed: " + se[-300:]
    return json.loads(m.group(1)), ""

# ---------- tasks ----------
SUF = R2.CODE_SUF
def strip_suf(p):
    for s in (SUF, "\n\nUse only the Python 3 standard library. Put the complete solution in one ```python code block. Do not include tests or example calls in that block."):
        if p.endswith(s): return p[:-len(s)]
    return p

def all_tasks():
    T = []
    if os.environ.get("H2H3_RERUN"):                  # round-2 single-shot tasks; off by default, round2-single64k.jsonl covers them
        for t in R2.SINGLE + [R2.tile_task()]:
            t = dict(t); t["prompt"] = strip_suf(t["prompt"]) + SUF; t["cat"] = "rerun"; T.append(t)
    T.append(dict(id="s_literal", cat="single", ban=("ast",), ref=MI.LIT_REF, cases=MI.LIT_CASES, pre=MI.LIT_PRE, prompt=MI.LIT_PROMPT + SUF))
    T.append(dict(id="s_forbidden", cat="single", ref=MI.FORB_REF, cases=MI.forb_cases(), pre="from solution import *\n", case_time=30, prompt=MI.FORB_PROMPT + SUF))
    T.append(dict(id="l_contract2", cat="long"))
    T.append(dict(id="a_sql", cat="agent", files=SQ.sql_files(), pre=SQ.SQL_PRE, cases=SQ.SQL_CASES, prompt=SQ.SQL_PROMPT, case_time=15,
                  fix={"executor.py": SQ.SQL_REF}))
    T.append(dict(id="a_sheet", cat="agent", files={"sheet.py": SH.make_starter(), "README.md": SH.SHEET_README, "tests_visible.py": SH.SHEET_VISIBLE},
                  fix={"sheet.py": SH.SHEET_REF}, pre=SH.SHEET_PRE, cases=SH.SHEET_CASES, prompt=SH.SHEET_PROMPT, case_time=20))
    return T

# ---------- server helpers ----------
def post(path, body, timeout=3600):
    r = urllib.request.Request(BASE + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(r, timeout=timeout))

def _tp(model):
    return f"/upstream/{model}" if TOKEN_PREFIX is None else TOKEN_PREFIX

def count_tokens(model, msgs):
    """Exact prompt size via the model's own chat template and tokenizer; falls back to a cautious estimate."""
    try:
        p = post(f"{_tp(model)}/apply-template", {"messages": msgs}, 600)["prompt"]
        return len(post(f"{_tp(model)}/tokenize", {"content": p}, 600)["tokens"])
    except Exception:
        return int(sum(len(json.dumps(m)) for m in msgs) / 2.5)

def chat(model, msgs, max_tokens, seed, tools=None):
    body = {"model": model, "messages": msgs, "max_tokens": max_tokens, "seed": seed, "cache_prompt": True}
    if tools: body["tools"] = tools
    return post("/v1/chat/completions", body)

def stats_add(st, r):
    R2.stats_add(st, r)
    st["max_prompt"] = max(st.get("max_prompt", 0), (r.get("usage") or {}).get("prompt_tokens") or 0)

# ---------- runs ----------
AGENT_SYS = R2.AGENT_SYS + " Your context window is limited: older tool output may be removed from the conversation during long sessions, so re-read files when you need them."

def compact(msgs, keep=6):
    n = 0
    for m in msgs[2:-keep]:
        if m["role"] == "tool" and len(m["content"]) > 200:
            m["content"] = "[older tool output removed to save context]"; n += 1
        elif m["role"] == "assistant":
            for c in m.get("tool_calls") or []:
                a = c["function"].get("arguments") or ""
                if len(a) > 400:
                    try:
                        j = json.loads(a)
                        if isinstance(j, dict) and "content" in j:
                            j["content"] = "[file content removed to save context]"
                            c["function"]["arguments"] = json.dumps(j); n += 1
                    except Exception:
                        pass
            if len(m.get("content") or "") > 2000:
                m["content"] = m["content"][:1000] + " [...]"; n += 1
    return n

def agent_run(model, task, seed):
    d = tempfile.mkdtemp(prefix="h2h3")
    st = dict(tokens=0, gen_s=0.0, prompt_tokens=0, prompt_s=0.0, turns=0, tool_errors=0, writes=0, test_runs=0,
              compactions=0, stop="", refused="", max_reply=0)
    t0 = time.time()
    try:
        for k, v in task["files"].items():
            with open(os.path.join(d, k), "w") as f: f.write(v)
        msgs = [{"role": "system", "content": AGENT_SYS}, {"role": "user", "content": task["prompt"]}]
        while True:
            if st["turns"] >= AGENT_TURNS: st["stop"] = "turn limit"; break
            if st["tokens"] >= AGENT_TOKENS: st["stop"] = "token limit"; break
            if time.time() - t0 > AGENT_WALL: st["stop"] = "time limit"; break
            used = count_tokens(model, msgs) + TOOL_TOKENS
            if CTX - used - SAFETY < MIN_ROOM:
                st["compactions"] += 1; compact(msgs)
                used = count_tokens(model, msgs) + TOOL_TOKENS
                if CTX - used - SAFETY < 4000: st["stop"] = "context full"; break
            mt = min(AGENT_REPLY, CTX - used - SAFETY, AGENT_TOKENS - st["tokens"])
            st["max_reply"] = max(st["max_reply"], mt)
            try:
                r = chat(model, msgs, mt, seed + st["turns"], R2.TOOLS)
            except urllib.error.HTTPError as e:
                st["stop"] = f"http {e.code}: {e.read()[:200].decode('utf8', 'replace')}"; break
            except Exception as e:
                st["stop"] = f"error: {e}"; break
            stats_add(st, r); st["turns"] += 1
            c = r["choices"][0]; m = c["message"]
            calls = m.get("tool_calls") or []
            if c.get("finish_reason") == "length": st["stop"] = "reply hit token limit"; break
            if not calls: st["stop"] = "stopped without finish"; break
            msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
            done = False
            for call in calls:
                fn = call["function"]["name"]
                try:
                    args = json.loads(call["function"].get("arguments") or "{}")
                    if not isinstance(args, dict): raise ValueError
                except Exception:
                    st["tool_errors"] += 1; res = "error: arguments were not valid JSON"; args = None
                if args is not None:
                    if fn == "finish": done = True; res = "ok"
                    else: res = R2.tool(d, fn, args, st)
                msgs.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": res})
            if done: st["stop"] = "finish"; break
        for f in os.listdir(d):   # PATCH 3 (as regrade3.py, 2026-11-08): the hidden grader never imports test files
            if re.match(r"^tests?_.*\.py$", f): os.remove(os.path.join(d, f))
        g = R2.guard_all(d)
        if g:
            st["refused"] = g; results = [[n, False, "refused"] for n, _ in task["cases"]]
        else:
            results, err = hidden(d, task)
            if err: st["refused"] = err; results = [[n, False, err[:80]] for n, _ in task["cases"]]
        files = {}
        for f in os.listdir(d):
            if not f.startswith("_") and f.endswith((".py", ".md")):
                with open(os.path.join(d, f)) as fh: files[f] = fh.read()
        return dict(results=results, files=files, wall=round(time.time() - t0, 1), **st)
    finally:
        shutil.rmtree(d, ignore_errors=True)

def grade_code(task, code, st):
    d = tempfile.mkdtemp(prefix="h2h3")
    try:
        with open(os.path.join(d, "solution.py"), "w") as f: f.write(code)
        g = R2.guard_all(d, task.get("ban", ()))
        if g:
            st["refused"] = g; return [[n, False, "refused"] for n, _ in task["cases"]]
        res, err = hidden(d, task)
        if err: st["refused"] = err; res = [[n, False, err[:80]] for n, _ in task["cases"]]
        return res
    finally:
        shutil.rmtree(d, ignore_errors=True)

def single_run(model, task, seed):
    st = dict(tokens=0, gen_s=0.0, prompt_tokens=0, prompt_s=0.0, turns=1, stop="", refused="")
    t0 = time.time()
    msgs = [{"role": "user", "content": task["prompt"]}]
    mt = min(SINGLE_TOKENS, CTX - count_tokens(model, msgs) - SAFETY); st["max_reply"] = mt
    r = chat(model, msgs, mt, seed)
    stats_add(st, r)
    c = r["choices"][0]; t = c["message"].get("content") or ""
    st["stop"] = c.get("finish_reason")
    b = re.findall(r"```(?:python|py)?\s*\n(.*?)```", t, re.S)
    if not b:
        return dict(results=[[n, False, "no code block"] for n, _ in task["cases"]], content=t[-3000:], wall=round(time.time() - t0, 1), **st)
    res = grade_code(task, b[-1], st)
    return dict(results=res, content=b[-1], wall=round(time.time() - t0, 1), **st)

def long_run(model, seed):
    st = dict(tokens=0, gen_s=0.0, prompt_tokens=0, prompt_s=0.0, turns=1, stop="", refused="")
    t0 = time.time()
    msgs = [{"role": "user", "content": MI.long_doc()}]
    mt = CTX - count_tokens(model, msgs) - SAFETY; st["max_reply"] = mt
    r = chat(model, msgs, mt, seed)
    stats_add(st, r)
    c = r["choices"][0]; t = c["message"].get("content") or ""
    st["stop"] = c.get("finish_reason")
    return dict(results=MI.grade_long(t), content=t[-1500:], wall=round(time.time() - t0, 1), **st)

def do_task(m, t, seed):
    if t["cat"] == "agent": return agent_run(m, t, seed)
    if t["cat"] == "long": return long_run(m, seed)
    return single_run(m, t, seed)

def run(ms):
    done = set()
    if os.path.exists(RES):
        for l in open(RES):
            r = json.loads(l); done.add((r["model"], r["id"], r["rep"]))
    T = all_tasks()
    for rep in range(REPS):                 # rep-major, so an early stop still leaves every model with a full pass
        for m in ms:
            for t in T:
                if (m, t["id"], rep) in done: continue
                rec = dict(model=m, id=t["id"], cat=t["cat"], rep=rep, started=time.strftime("%F %T"))
                try:
                    rec.update(do_task(m, t, 3000 + rep * 100))
                except Exception as e:
                    rec.update(results=[], stop=f"error: {e}", wall=0, tokens=0)
                with open(RES, "a") as f: f.write(json.dumps(rec) + "\n")
                a = sum(x[1] for x in rec["results"]); n = len(rec["results"])
                print(time.strftime("%T"), m, t["id"], rep, f"{a}/{n}", rec.get("stop"), rec.get("wall"), rec.get("tokens"), flush=True)
    print("ALL DONE", flush=True)

def report():
    rs = [json.loads(l) for l in open(RES)] if os.path.exists(RES) else []
    T = all_tasks()
    print(f"runs done {len(rs)}/{len(T) * REPS * len(MODELS)}")
    for r in rs:
        a = sum(x[1] for x in r["results"]); n = len(r["results"]) or 1
        tps = r["tokens"] / r["gen_s"] if r.get("gen_s") else 0
        print(f"{r['model'][:6]} rep{r['rep']} {r['id']:12} {a:>3}/{n:<3} {str(r.get('stop',''))[:24]:24} {r['wall']:>7}s {r['tokens']:>7} tok {tps:>4.0f} t/s "
              f"turns {r.get('turns','-')} compact {r.get('compactions','-')} {('REFUSED '+r['refused'][:50]) if r.get('refused') else ''}")
        fails = [x[0] for x in r["results"] if not x[1]][:8]
        if fails: print("        missed:", "; ".join(fails))
    def score(y):
        v = [sum(c[1] for c in r["results"]) / (len(r["results"]) or 1) for r in y]
        return (100 * sum(v) / len(v)) if v else float("nan")
    print("\nscore = average fraction of hidden checks passed, per run")
    for m in MODELS:
        x = [r for r in rs if r["model"] == m]
        if not x: continue
        cats = " ".join(f"{c} {score([r for r in x if r['cat'] == c]):5.1f}%" for c in ("rerun", "single", "long", "agent"))
        lim = sum(1 for r in x if r.get("stop") in ("length", "reply hit token limit", "token limit", "context full", "time limit", "turn limit"))
        print(f"{m:18} overall {score(x):5.1f}%  {cats}  hit a limit {lim}/{len(x)}  time {sum(r['wall'] for r in x)/60:6.1f} min  tokens {sum(r['tokens'] for r in x):>8}")

# ---------- checks ----------
def selftest():
    bad = 0
    T = {t["id"]: t for t in all_tasks()}
    # agent tasks: starter must fail, and the reference (sheet) must pass every check
    for tid in ("a_sql", "a_sheet"):
        t = T[tid]
        d = tempfile.mkdtemp(prefix="h2h3")
        for k, v in t["files"].items():
            with open(os.path.join(d, k), "w") as f: f.write(v)
        g = R2.guard_all(d)
        res, e = hidden(d, t)
        p = sum(x[1] for x in res)
        vis, vse = R2.py("tests_visible.py", d, 40)
        print(tid, f"starter {p}/{len(t['cases'])}", "guard:", g, "visible:", "passes" if "passed" in vis else vse.strip().splitlines()[-1][:100] if vse.strip() else "no output", e)
        if g or e or p >= len(t["cases"]) * 0.6: bad += 1; print("   <<<< PROBLEM")
        if "fix" in t:
            for k, v in t["fix"].items():
                with open(os.path.join(d, k), "w") as f: f.write(v)
            res, e = hidden(d, t); p2 = sum(x[1] for x in res)
            vis, _ = R2.py("tests_visible.py", d, 40)
            print(tid, f"reference {p2}/{len(t['cases'])}", "visible:", "passes" if "passed" in vis else "FAILS", "guard:", R2.guard_all(d), e)
            if p2 != len(t["cases"]) or "passed" not in vis: bad += 1; print("   <<<< PROBLEM", [x for x in res if not x[1]][:5])
        shutil.rmtree(d, ignore_errors=True)
    # sheet starter: which cases does it fail?
    t = T["a_sheet"]; d = tempfile.mkdtemp(prefix="h2h3")
    for k, v in t["files"].items():
        with open(os.path.join(d, k), "w") as f: f.write(v)
    res, _ = hidden(d, t); print("   sheet starter passes:", [x[0] for x in res if x[1]])
    shutil.rmtree(d, ignore_errors=True)
    # SQL oracle: every ordered query must not depend on insertion order, and show results
    ns = {"T": {"users": SQ.USERS, "orders": SQ.ORDERS}}; exec(SQ.DB_SRC, ns)
    for name, qs in SQ.GROUPS:
        for q in qs:
            a, b = ns["_sql"](q), ns["_sql"](q, rev=True)
            if " ORDER BY " in q.upper() and a != b: bad += 1; print("   <<<< ORDER TIES", q)
            if " ORDER BY " not in q.upper() and sorted(map(repr, a)) != sorted(map(repr, b)): bad += 1; print("   <<<< UNSTABLE", q)
    # single-shot references
    for tid in ("s_literal", "s_forbidden"):
        t = T[tid]; st = {}
        t2 = dict(t, ban=()) if tid == "s_literal" else t
        res = grade_code(t2, t["ref"], st) if tid != "s_literal" else None
        if tid == "s_literal":
            d = tempfile.mkdtemp(prefix="h2h3")
            with open(os.path.join(d, "solution.py"), "w") as f: f.write(t["ref"])
            res, e = hidden(d, t); shutil.rmtree(d, ignore_errors=True)
        p = sum(x[1] for x in res)
        print(tid, f"reference {p}/{len(t['cases'])}", st.get("refused", ""))
        if p != len(t["cases"]): bad += 1; print("   <<<< PROBLEM", [x for x in res if not x[1]][:5])
    ns = {}; exec(MI.FORB_REF, ns)
    for a, fb, n in MI.FORB_INPUTS:
        if n <= 12:
            x, y = ns["count_avoiding"](a, fb, n), MI.brute(a, fb, n)
            if x != y: bad += 1; print("   <<<< FORB MISMATCH", a, fb, n, x, y)
    t0 = time.time(); ns["count_avoiding"]("ab", MI.FORB_INPUTS[15][1], 10**18); print("forbidden: largest case", round(time.time() - t0, 2), "s")
    # literal_eval inputs: how many are valid
    import ast, warnings; warnings.simplefilter("ignore"); ok = 0
    for s in MI.LIT_INPUTS:
        try: ast.literal_eval(s); ok += 1
        except Exception: pass
    print("literal inputs", len(MI.LIT_INPUTS), "valid", ok, "cases", len(MI.LIT_CASES))
    # long document
    print("long grader:", [x[1] for x in MI.grade_long("ANSWER1: 515 units\nANSWER2: Tavi\nANSWER3: **40**\nANSWER4: the Ibsley depot\nANSWER5: 5\nANSWER6: K-9102")])
    print("long doc chars:", len(MI.long_doc()))
    print("tasks", len(T), "runs", len(T) * REPS * len(MODELS))
    print("SELFTEST", "OK" if not bad else f"FAILED {bad}")

if __name__ == "__main__":
    a = sys.argv[1:] or ["selftest"]
    if a[0] == "selftest": selftest()
    elif a[0] == "tokens":
        for m in (a[1:] or MODELS): print(m, "long prompt tokens:", count_tokens(m, [{"role": "user", "content": MI.long_doc()}]))
    elif a[0] == "smoke":
        t = {x["id"]: x for x in all_tasks()}[a[2] if len(a) > 2 else "a_sheet"]
        r = do_task(a[1], t, 1); print(json.dumps({k: v for k, v in r.items() if k not in ("files", "content")})[:2000])
    elif a[0] == "run": run(a[1:] or MODELS)
    elif a[0] == "report": report()
