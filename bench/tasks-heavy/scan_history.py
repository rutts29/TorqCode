#!/usr/bin/env python3
"""List first-parent commits of Rich with at least 40 source lines (up to 900) and 10 added test lines.

usage: run in a Rich clone: scan_history.py > scan.tsv
columns: date, sha, source lines, +, -, source files, tests +, tests -, test files, subject, files
"""
import subprocess
def g(*a): return subprocess.run(['git',*a],capture_output=True,text=True).stdout
out=[]
for line in g('log','--first-parent','--format=%H%x09%P%x09%ad%x09%s','--date=short').splitlines():
    h,p,d,s=line.split('\t',3)
    ps=p.split()
    if not ps: continue
    base=ps[0]
    sa=sr=ta=tr=0; sf=[];tf=[]
    for l in g('diff','--numstat',base,h,'--','rich','tests').splitlines():
        a,r,f=l.split('\t')
        if a=='-': continue
        a=int(a);r=int(r)
        if f.startswith('rich/'):
            sa+=a;sr+=r;sf.append(f)
        else:
            ta+=a;tr+=r;tf.append(f)
    src=sa+sr
    if src>=40 and ta>=10 and src<=900:
        out.append((d,h[:10],src,sa,sr,len(sf),ta,tr,len(tf),s[:70],','.join(x.replace('rich/','') for x in sf[:6])))
for o in out: print('\t'.join(map(str,o)))
