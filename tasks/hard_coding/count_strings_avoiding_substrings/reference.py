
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
