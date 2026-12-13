def parse_csv_line(line):
    o=[];f=[];q=False;i=0
    while i<len(line):
        c=line[i]
        if q:
            if c=='"':
                if i+1<len(line) and line[i+1]=='"': f.append('"');i+=1
                else: q=False
            else: f.append(c)
        elif c=='"': q=True
        elif c==',': o.append("".join(f));f=[]
        else: f.append(c)
        i+=1
    o.append("".join(f));return o
