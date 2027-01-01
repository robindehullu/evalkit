
M = 10**9 + 7
def count_tilings(m, n):
    if m * n % 2: return 0
    size = 1 << m
    T = [[0] * size for _ in range(size)]
    def fill(pos, cur, nxt):
        if pos == m:
            T[cur][nxt] = (T[cur][nxt] + 1) % M; return
        if cur >> pos & 1:
            fill(pos + 1, cur, nxt)
        else:
            fill(pos + 1, cur, nxt | 1 << pos)
            if pos + 1 < m and not cur >> (pos + 1) & 1:
                fill(pos + 2, cur, nxt)
    for s in range(size):
        fill(0, s, 0)
    v = [0] * size; v[0] = 1
    def mul(A, B):
        C = [[0] * size for _ in range(size)]
        for i in range(size):
            Ai = A[i]; Ci = C[i]
            for k in range(size):
                a = Ai[k]
                if a:
                    Bk = B[k]
                    for j in range(size):
                        if Bk[j]: Ci[j] = (Ci[j] + a * Bk[j]) % M
        return C
    e = n
    while e:
        if e & 1:
            v = [sum(v[i] * T[i][j] for i in range(size)) % M for j in range(size)]
        T = mul(T, T); e >>= 1
    return v[0]
