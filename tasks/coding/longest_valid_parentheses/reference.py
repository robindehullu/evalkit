def longest_valid_parens(s):
    st=[-1];b=(0,0)
    for i,c in enumerate(s):
        if c=="(": st.append(i)
        else:
            st.pop()
            if not st: st.append(i)
            elif i-st[-1]>b[1]: b=(st[-1]+1,i-st[-1])
    return b
