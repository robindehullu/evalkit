from collections import Counter
def min_window(s,t):
    if not t: return ""
    n=Counter(t);m=len(t);l=0;b=""
    for r,c in enumerate(s):
        if n[c]>0: m-=1
        n[c]-=1
        while m==0:
            if not b or r-l+1<len(b): b=s[l:r+1]
            n[s[l]]+=1
            if n[s[l]]>0: m+=1
            l+=1
    return b
