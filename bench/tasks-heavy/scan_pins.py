#!/usr/bin/env python3
"""Approach (b): at each release tag, which candidates of 60 to 500 source lines revert textually?

For every tag (last of each minor, from v9) and the pin, tries `git apply --cached -R --check` of the
whole merge diff under rich/ and tests/. Candidates are from 2020-10 on.

usage: run in a scratch Rich clone (it overwrites the index): scan_pins.py <scan.tsv>
"""
import subprocess
import sys
def g(*a,inp=None):
    return subprocess.run(['git',*a],capture_output=True,text=True,input=inp)
rows=[l.rstrip('\n').split('\t') for l in open(sys.argv[1])]
cands=[r for r in rows if 60<=int(r[2])<=500 and r[0]>='2020-10-01']
tags=[t for t in g('tag','--sort=creatordate').stdout.split() if t.startswith('v') and t.split('.')[0][1:].isdigit() and int(t.split('.')[0][1:])>=9]
seen={}
for t in tags:
    seen['.'.join(t.split('.')[:2])]=t
pins=list(seen.values())+['9d8f9a372cc5916fd4781fec207ced7ddac2f08f']
print(f'# {len(cands)} candidates; pin / date / how many revert textually / which')
for pin in pins:
    date=g('log','-1','--format=%ad','--date=short',pin).stdout.strip()
    ok=[]
    for r in cands:
        d,h=r[0],r[1]
        if d>date: continue
        if g('merge-base','--is-ancestor',h,pin).returncode: continue
        diff=g('diff',f'{h}^1',h,'--','rich','tests').stdout
        g('read-tree',pin)
        if g('apply','--cached','-R','--check','-',inp=diff).returncode==0:
            ok.append((int(r[2]),r[9][:48]))
    print(pin[:10],date,len(ok))
    for s,n in sorted(ok,reverse=True): print('    ',s,n)
