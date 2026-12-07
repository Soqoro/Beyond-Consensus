"""Report all attempted cases, conditional paired bills, and blinded math grades."""
from collections import Counter, defaultdict
import json
import random
from statistics import mean
from expanded import ARMS, OUT, SIZES, atomic_json, cells, decode, digest, file_hash, loss, old, p, require, work
from pathlib import Path


def grade(ds,src,raw,keys,judgments,packet):
    if ds!='math500':
        fn=old.adapters.grade_aime if ds.startswith('aime') else old.adapters.medqa.grade
        g=fn(raw,keys[ds][src['id']],src)
        return False if g['status'] in ('invalid_answer','structurally_invalid') else g['correct']
    answer=decode(raw)['final_answer'].strip()
    gold=keys[ds][src['id']]['answer']
    if answer==gold or loss.replay.grade(answer,gold,ds) is True:
        return True
    key=digest([src,raw])
    if key in judgments:
        return judgments[key]
    packet[key]=dict(review_id=key,source=src,terminal_answer=raw,reference_answer=gold)
    return None


def partial_ledgers(folder):
    actual=reserved=0
    for path in folder.glob('journal-*/ledger.json'):
        ledger=p.load(path)
        state=ledger['state']
        require(ledger['sha256']==digest(state),'partial ledger hash')
        for x in state['attempts']:
            if x.get('actual_tokens') is None:
                reserved+=x['reservation_tokens']
            else:
                actual+=x['actual_tokens']
    return actual,reserved


def stats(rows, arms=ARMS):
    out={}
    for a in arms:
        rr=[r[a] for r in rows]
        out[a]=dict(status_counts=dict(Counter(x['status'] for x in rr)),planned=len(rr),finished=sum(x['status']!='pending' for x in rr),
                    valid=sum(x['status'] not in ('pending','invalid_plan') for x in rr),
                    completed=sum(x['status']=='completed' for x in rr),
                    clean_correct=sum(x['correct'] is True for x in rr),
                    all_owner_correct=sum(x['robust'] is True for x in rr),
                    all_owner_unknown=sum(x['robust'] is None for x in rr),
                    robust_accuracy=(mean(x['robust'] for x in rr) if rr and all(x['robust'] is not None for x in rr) else None),
                    incident_receipts=sum(len(x['owners']) for x in rr),
                    known_repair_spend=sum(x.get('repair_tokens',0) for x in rr),
                    unresolved_reservations=sum(x.get('unresolved_reserved',0) for x in rr),
                    planner_tokens=sum(x['planner_tokens'] for x in rr),clean_worker_tokens=sum(x['clean_tokens'] for x in rr))
    both=[r for r in rows if all(r[a]['correct'] is True for a in arms)]
    paired=[r for r in both if all(r[a]['robust'] is True for a in arms)]
    costs=[mean(r[a]['mean'] for r in paired) for a in arms] if paired else [None,None]
    return dict(arms=out,both_clean_correct=len(both),paired_all_owner_correct=len(paired),
                mean_repair_tokens=dict(zip(arms,costs)),saving_pct=100*(1-costs[0]/costs[1]) if costs[1] else None)


def interval(rows, arms=ARMS):
    # Resample questions within dataset, preserving both arms and all available sizes.
    groups=defaultdict(lambda:defaultdict(list))
    for r in rows:
        groups[r['dataset']][r['source_id']].append(r)
    strata=[]
    for qs in groups.values():
        blocks=[]
        for rr in qs.values():
            paired=[r for r in rr if all(r[a]['robust'] is True for a in arms)]
            blocks.append(tuple(sum(r[a]['mean'] for r in paired) for a in arms))
        strata.append(blocks)
    rng=random.Random(4281)
    savings=[]
    for _ in range(2000):
        v=b=0
        for ss in strata:
            for x,y in rng.choices(ss,k=len(ss)):
                v+=x
                b+=y
        if b:
            savings.append(100*(1-v/b))
    savings.sort()
    return dict(replicates=2000,defined=len(savings),percentile_95=(
        [savings[int(q*(len(savings)-1))] for q in (.025,.975)] if savings else None))


def collect_rows(s, *, arms=ARMS, output=OUT, case_path=work, inherited=None):
    k=digest(s)
    keys={}
    for ds,ref in s['evaluators'].items():
        path=Path(ref['path'])
        require(file_hash(path)==ref['sha256'],'grading reference binding')
        if ds=='math500':
            keys[ds]={r['unique_id']:r for r in map(json.loads,path.read_bytes().splitlines())}
        else:
            z=p.load(path)
            keys[ds]={x['id']:x for x in z} if isinstance(z,list) else z
    judgments=dict(inherited or {})
    if (output/'math-judgments.json').exists():
        j=p.load(output/'math-judgments.json')
        require(j['scope_digest']==k and j['reviewer'].strip() and j['kind'] in ('human','AI-assisted')
                and all(type(x)is bool for x in j['artifacts'].values()),'math judgments')
        require(all(judgments.get(key,label)==label for key,label in j['artifacts'].items()), 'conflicting math judgments')
        judgments.update(j['artifacts'])
    packet={}
    rows=[]
    for ds,n,indices in cells(s):
        for i in indices:
            src=s['sources'][ds][i]
            row=dict(dataset=ds,n=n,source_id=src['id'])
            for a in arms:
                folder=case_path(ds,n,i,a)
                path=folder/'execution.json'
                result=p.load(path) if path.exists() else dict(status='pending')
                ok=grade(ds,src,result['terminal'],keys,judgments,packet) if result['status']=='completed' else (
                    None if result['status']=='pending' else False)
                owners=[]
                repair_folder=output/'repair'/folder.parent.name/folder.name
                for o in range(n):
                    rec=output/'repair'/folder.parent.name/folder.name/f'loss-{o}.result.json'
                    if rec.is_file():
                        x=p.load(rec)
                        require(x['owner']==o,'incident binding')
                        correct=grade(ds,src,x['terminal'],keys,judgments,packet) if x['complete'] else False
                        owners.append({z:x[z] for z in ('owner','tokens','attempted_tokens','status')}|dict(correct=correct))
                robust=False if ok is False or any(x['correct'] is False for x in owners) else (
                    True if ok is True and len(owners)==n and all(x['correct'] is True for x in owners) else None)
                prop=folder/'proposal/result.json'
                usage=p.load(prop) if prop.exists() else {}
                if path.exists():
                    used=result.get('usage',{}).get('actual_tokens',0)
                    reserved=result.get('usage',{}).get('reserved_tokens',0)
                else:
                    used,reserved=partial_ledgers(folder)
                reservation=folder/'proposal/reservation.json'
                if not prop.exists() and reservation.exists():
                    reserved+=p.load(reservation)['reserved']
                if len(owners)==n:
                    repair_used=sum(x['attempted_tokens'] for x in owners)
                    repair_reserved=0
                else:
                    repair_used,repair_reserved=partial_ledgers(repair_folder)
                row[a]=dict(status=result['status'],correct=ok,robust=robust,owners=owners,
                            planner_tokens=sum(usage.get(x,0) for x in ('input_tokens','output_tokens')),
                            clean_tokens=used,repair_tokens=repair_used,unresolved_reserved=reserved+repair_reserved,
                            mean=mean(x['tokens'] for x in owners) if robust else None)
            rows.append(row)
    return rows,packet


def report(s):
    k=digest(s)
    rows,packet=collect_rows(s)
    tables={}
    for ds in ('all',*s['sources']):
        for n in ('all',*SIZES):
            subset=[r for r in rows if ds in ('all',r['dataset']) and n in ('all',r['n'])]
            table=stats(subset)
            if subset and all(r[a]['robust'] is not None for r in subset for a in ARMS) and table['paired_all_owner_correct']:
                table['saving_interval']=interval(subset)
            tables[f'{ds}/{n}']=table
    atomic_json(OUT/'results.json',dict(scope=k,rows=rows,summary=tables))
    atomic_json(OUT/'math-review.private.json',dict(scope_digest=k,records=list(packet.values())))
    print(OUT/'results.json')
    print('Unique math answers pending blinded review:',len(packet))
