"""Frozen single-question clean and owner-loss comparison. Browser-terminal launcher."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import evaluate_step640 as tuned
import compare_loss as loss
from bc_phase2 import math500
from beyond_consensus.util import atomic_json, directory_lock, file_hash
from bc_phase2.joint_schema import decode, require
from bc_phase2.model import Invalid, digest

old, p = tuned.old, tuned.pilot
ARMS = loss.ARMS
OUT = old.OUT.parent / 'step640-27b-expanded-v1'
TARGET = dict(math500=50, medqa=50, aime2025=15, aime2026=15)
SIZES = range(2, 9)
SEED = 4281
MATH = old.OUT.parent.parent/'datasets/math500/6e4ed1a2a79a.xuhury8t/test.jsonl'
VISUAL = re.compile(r'\[asy\]|<image>|\b(diagram|photograph|as shown|shown below|figure below|image below)\b', re.I)


def code(directory=HERE):
    return digest({str(f.relative_to(directory)):file_hash(f) for f in sorted(directory.rglob('*.py'))})


def select(ds, rows, excluded, metadata, used, count):
    groups = {}
    for src in rows:
        ident = old.adapters.faithful_identity(src)[1]
        groups.setdefault(ident, []).append(src)
    pool = [x[0] for h,x in groups.items() if len(x)==1 and h not in used
            and x[0]['id'] not in excluded and not VISUAL.search(' '.join(
                [x[0].get('problem', x[0].get('question','')), *x[0].get('options',{}).values()]))]
    require(len(pool)>=count, f'{ds}: only {len(pool)} eligible for {count}')
    require(len({r['id'] for r in pool})==len(pool),'duplicate source ID')
    counts = Counter()
    ranks = {r['id']:digest([SEED,ds,r['id']]) for r in pool}
    chosen = []
    while len(chosen)<count:
        def rank(r):
            strata = metadata.get(r['id'], ())
            return (*[counts[i,k] for i,k in enumerate(strata)],ranks[r['id']])
        item=min(pool,key=rank)
        pool.remove(item)
        chosen.append(item)
        for i,k in enumerate(metadata.get(item['id'], ())):
            counts[i,k]+=1
    return chosen


def prepare():
    parent, model, _ = tuned.bound()
    seen = {old.adapters.faithful_identity(r)[1] for rr in parent['sources'].values() for r in rr}
    exclusions = {r['id'] for rr in parent['sources'].values() for r in rr}
    extras = p.load(HERE/'historical-exclusions.json')
    exclusions.update(extras)
    math_path=Path(os.environ.get('EXPANDED_MATH_JSONL',MATH))
    require(file_hash(math_path)==math500.SHA256,'pinned MATH test.jsonl')
    math_rows=[json.loads(line) for line in math_path.read_bytes().splitlines()]
    strata={r['unique_id']:(r['subject'],r['level']) for r in math_rows}
    require(len(strata)==500,'MATH metadata')
    public={}
    strata_used={}
    refs=dict(parent['evaluators'], math500=dict(path=str(math_path),sha256=math500.SHA256))
    pools={}
    for ds in TARGET:
        if ds.startswith('aime'):
            path=Path(refs[ds]['path']).with_name('source.public.json')
            module=old.year25 if ds=='aime2025' else old.year26
            require(file_hash(path)==module.PUBLIC_HASH,'pinned AIME public release')
            pools[ds]=p.load(path)
        elif ds=='math500':
            pools[ds]=[dict(id=r['unique_id'],problem=r['problem']) for r in math_rows]
        else:
            pools[ds]=list(p.launch.public_rows(p.parent(ds),ds).values())
    normalized=Counter(old.adapters.faithful_identity(r)[1] for rr in pools.values() for r in rr)
    seen.update(h for h,frequency in normalized.items() if frequency>1)
    seen.update(old.adapters.faithful_identity(r)[1] for rr in pools.values() for r in rr if r['id'] in exclusions)
    for ds,count in TARGET.items():
        rows=pools[ds]
        selected=select(ds,rows,exclusions,strata if ds=='math500' else {},seen,count)
        public[ds]=selected
        seen.update(old.adapters.faithful_identity(r)[1] for r in selected)
        if ds=='math500':
            originals={r['unique_id']:r for r in math_rows}
            require(all(originals[r['id']]['problem']==r['problem'] for r in selected),'MATH text binding')
            strata_used={r['id']:strata[r['id']] for r in selected}
        else:
            ref=refs[ds]
            require(file_hash(Path(ref['path']))==ref['sha256'],'private reference changed')
            keys=p.load(Path(ref['path']))
            if isinstance(keys,list):
                keys={k['id']:k for k in keys}
            for r in selected:
                key=keys[r['id']]
                require(key['status']=='known' and key['public_digest']==digest(r),'missing bound key')
    fit={}
    for idx,path in enumerate(map(Path,model['paths'])):
        tok=p.tokenizer(path)
        for n in SIZES:
            old.verify_grammar(tok,path,n)
            for ds,rows in public.items():
                for src in rows:
                    ids=p.render(tok,old.experiment.request(ds,src,n))
                    require(len(ids)<=p.INPUT,'planner overflow before submission')
                    fit[f"{idx}/{n}/{ds}/{src['id']}"]=digest(ids)
    scope=dict(protocol=OUT.name,parent=tuned.PARENT,model=digest(model),weights=tuned.WEIGHTS,
               implementation=code(),seed=SEED,arms=ARMS,sizes=list(SIZES),sources=public,
               evaluators=refs,fit=fit,math_strata=strata_used,exclusion_digest=digest(sorted(exclusions)),
               aime_strata='seeded release sample; verified contest positions unavailable',
               gpqa='50 reserved, separately pending Diamond qualification',parallelism=4,
               planner_calls=1820,clean_worker_call_cap=12740,clean_token_cap=14560*16384)
    p.save_once(OUT/'scope.json',scope)
    print(json.dumps(dict(scope=digest(scope),sources={ds:len(v) for ds,v in public.items()},
                          planner_calls=1820,clean_worker_call_cap=12740,gpqa=scope['gpqa']),indent=2))
    return scope


def cells(s):
    return [(ds,n,list(range(i,min(i+5,len(ss))))) for ds,ss in s['sources'].items()
            for n in SIZES for i in range(0,len(ss),5)]


def work(ds,n,i,arm):
    return OUT/'clean'/f'{ds}-{n}'/f'{arm}-{i}'


def transport(tok,worker,ds,n,model):
    import torch
    tasks=[dict(id=f't{i}',fields=old.experiment.fields(ds,i,n+2)) for i in range(n+2)]
    tr=p.TaskTransport(tok,worker,torch,tasks=tasks)
    expected=p.parent('medqa')['model']
    require(tr.tokens==expected['generation_tokens'] and tr.template==expected['non_thinking_verification'],'worker settings')
    tr.binding.update(evidence='real_single_question_clean_pilot',inventory_digest=model['inventory27'])
    return tr


def proposals(s, ds,n,indices,arm,model,tok):
    idx=ARMS.index(arm)
    for i in indices:
        folder=work(ds,n,i,arm)
        folder.mkdir(exist_ok=False,parents=True)
        src=s['sources'][ds][i]
        req=old.experiment.request(ds,src,n)
        require(digest(p.render(tok,req))==s['fit'][f"{idx}/{n}/{ds}/{src['id']}"],'rendered prompt changed')
        obs=p.planner_call(model,tok,req,old.experiment.grammar(n),folder/'proposal')
        try:
            require(obs['boundary_valid'],'response boundary')
            plan=decode(obs['raw'])
            old.experiment.validate(plan,n)
        except (Invalid,ValueError,TypeError,KeyError) as exc:
            atomic_json(folder/'execution.json',dict(status='invalid_plan',reason=str(exc)))
            continue
        atomic_json(folder/'plan.json',plan)


def clean(s,model,ds,n,indices):
    from peft import PeftModel
    with p.model_at(model,0) as (base,tok):
        adapter=PeftModel.from_pretrained(base,tuned.TRAIN/'step-640',is_trainable=False).eval()
        proposals(s,ds,n,indices,ARMS[0],adapter,tok)
        del adapter,base
    with p.model_at(model,1) as (worker,tok):
        proposals(s,ds,n,indices,ARMS[1],worker,tok)
        tr=transport(tok,worker,ds,n,model)
        key=digest(s)
        for arm in ARMS:
            for i in indices:
                folder=work(ds,n,i,arm)
                if not (folder/'plan.json').exists():
                    continue
                plan=p.load(folder/'plan.json')
                journal=p.SlotJournal(folder,tr,digest([key,ds,n,folder.name,plan]),n+2)
                result=old.experiment.execute(journal,ds,s['sources'][ds][i],n,plan)
                atomic_json(folder/'execution.json',dict(result,usage=journal.snapshot()['totals']))


def restore(s,model,ds,n,i,arm,dest):
    folder=work(ds,n,i,arm)
    src=s['sources'][ds][i]
    plan=p.load(folder/'plan.json')
    obs=p.load(folder/'proposal/result.json')
    require(obs['boundary_valid'] and decode(obs['raw'])==plan,'archived proposal')
    old.experiment.validate(plan,n)
    journal=loss.ArchivedCalls(folder,plan,digest([digest(s),ds,n,folder.name,plan]),model['inventory27'])
    payloads=loss.replay.layouts(ds,src,n,plan)
    tasks=[dict(id=x['task_id'],fields=x['required_string_fields'],source=src['id'],
                parents=[j['task_id'] for j in x['parents']],responsibility=x['responsibility']) for x in payloads]
    owners=[[t['id'] for t,v in zip(tasks,plan['tasks']) if v['owner']==o] for o in range(n)]
    ex=loss.replay.paired.execution(tasks,{src['id']:tasks[-1]['id']},owners)
    engine=loss.replay.Engine(journal,[src],dest,tasks)
    engine.payloads=payloads
    snap=engine.run(ex,'archived')
    result=p.load(folder/'execution.json')
    require(snap['complete'] and snap['full_cost']==result['usage']['actual_tokens']
            and snap['store'][ex.outputs[0][1]].value==result['terminal'],'clean replay mismatch')
    return engine,ex,snap


def repairs(s,model,ds,n,indices):
    with p.model_at(model,1) as (worker,tok):
        tr=transport(tok,worker,ds,n,model)
        for i in indices:
            for arm in ARMS:
                folder=work(ds,n,i,arm)
                result=p.load(folder/'execution.json')
                if result['status']!='completed':
                    continue
                dest=OUT/'repair'/folder.parent.name/folder.name
                dest.mkdir(exist_ok=False,parents=True)
                engine,ex,snap=restore(s,model,ds,n,i,arm,dest)
                engine.journal=p.SlotJournal(dest,tr,digest([digest(s),ds,n,i,arm,snap['snapshot_digest']]),n+2)
                for o in range(n):
                    slot=f'loss-{o}'
                    r=loss.recover(engine,ex,snap,f'o{o}',slot,None)
                    terminal=r['store'][ex.outputs[0][1]].value if r['complete'] else None
                    atomic_json(dest/(slot+'.result.json'),dict(complete=r['complete'],status=r['status'],
                                tokens=r['full_cost'],attempted_tokens=r['known_attempted_spend'],terminal=terminal,
                                snapshot=snap['snapshot_digest'],owner=o))


def schedules(s,phase):
    shards=cells(s)
    if phase=='clean':
        return shards
    # Shorter repair shards: one question, both arms and every owner.
    return [(ds,n,[i]) for ds,n,indices in shards for i in indices
            if any(p.load(work(ds,n,i,a)/'execution.json')['status']=='completed' for a in ARMS)]


def submit(s,phase, *, entry=None, partitions="HPCAIq"):
    entry = Path(entry or __file__).resolve()
    h=p.history
    require(not os.environ.get('SLURM_JOB_ID'),'login terminal required')
    scope=digest(s)
    if phase=='repair':
        for j in range(len(cells(s))):
            receipt = OUT/'clean'/f'complete-{j}.json'
            require(receipt.is_file() and p.load(receipt)==scope, f'clean shard {j} incomplete')
    shards=schedules(s,phase)
    if not shards:
        print('No completed clean workflows eligible for repair.')
        return
    folder=OUT/phase
    folder.mkdir(exist_ok=True)
    if phase=='repair':
        calls=0
        incidents=0
        for ds,n,indices in shards:
            for i in indices:
                for arm in ARMS:
                    case=work(ds,n,i,arm)
                    if p.load(case/'execution.json')['status']!='completed':
                        continue
                    plan=p.load(case/'plan.json')
                    old.experiment.validate(plan,n)
                    for owner in range(n):
                        affected=set()
                        for j,t in enumerate(plan['tasks']):
                            if t['owner']==owner or affected.intersection(t['parents']):
                                affected.add(j)
                        calls+=len(affected)
                        incidents+=1
        limits=dict(worker_calls=calls,incidents=incidents,token_cap=calls*16384)
    else:
        limits={k:s[k] for k in ('planner_calls','clean_worker_call_cap','clean_token_cap')}
    concurrency = s.get('parallelism', 4)
    require(type(concurrency) is int and 1 <= concurrency <= 4, 'invalid array GPU limit')
    slots = min(concurrency, len(shards))
    schedule=dict(phase=phase,scope=scope,shards=shards,limits=limits)
    print(json.dumps(dict(limits=limits,array_elements=len(shards),concurrent_gpus=slots,gpu_hour_ceiling=8*len(shards))),flush=True)
    key=digest(schedule)
    root=h.registry_root()
    with directory_lock(root/'.submission.lock'):
        path=folder/'submission.json'
        if path.exists():
            prior=p.load(path)
            require(prior['scope']==key,'scope changed')
            print('Existing Slurm array',prior['job'])
            return
        statefile=root/'registry.json'
        state=p.load(statefile)
        if s.get('account_external_gpu_job', False):
            h.guard(state, allow_accounted_overlap=True, requested_gpus=slots)
            # Only unrelated project jobs can share the four-GPU personal limit.
            registered = {r['job_id'] for r in state.get('jobs', [])}
            if registered:
                active = {j.split('_')[0] for j in old.active_gpu_jobs()}
                require(registered.isdisjoint(active), 'a registered campaign is still active')
        else:
            h.guard(state)
        require(not any(r.get('manifest_hash')==key for r in state.get('jobs',[])+state.get('completed_jobs',[])),'already registered')
        p.save_once(folder/'schedule.json',schedule)
        argv=['sbatch','--parsable',f'--array=0-{len(shards)-1}%{slots}','--job-name=bc-expanded-'+phase,
              f'--partition={partitions}','--gres=gpu:1','--cpus-per-task=4','--mem=128G','--time=08:00:00','--no-requeue',
              '--output='+str(folder/'slurm-%A_%a.log'),'--wrap='+shlex.join([sys.executable,'-I','-B',str(entry),'allocated',phase,key])]
        h.command(['sbatch','--test-only',*argv[1:]])
        state['uncertain_submission']=dict(manifest_hash=key,snapshot=str(HERE))
        atomic_json(statefile,state)
        job=h.command(argv).strip().split(';')[0]
        require(re.fullmatch('[0-9]+',job),'unexpected Slurm receipt')
        state['completed_jobs']=(state.get('completed_jobs',[])+state.get('jobs',[]))[-100:]
        state.update(uncertain_submission=None,jobs=[dict(job_id=job,manifest_hash=key,snapshot=str(HERE),output=str(folder),
                    concurrency=slots,physical_gpus_per_job=1,reserved_physical_gpus=slots,mode=s['protocol']+'/'+phase)])
        atomic_json(statefile,state)
        atomic_json(path,dict(job=job,scope=key))
        print(f'{phase}: Slurm array {job}, {len(shards)} elements, up to {slots} GPUs',flush=True)


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('prepare','submit','allocated','report'))
    parser.add_argument('phase',choices=('clean','repair'),nargs='?',default='clean')
    parser.add_argument('binding',nargs='?')
    args=parser.parse_args()
    OUT.mkdir(exist_ok=True)
    if args.action=='prepare':
        prepare()
        return
    s=p.load(OUT/'scope.json')
    require(s['implementation']==code(),'package code changed')
    if args.action=='submit':
        submit(s,args.phase)
        return
    if args.action=='report':
        from expanded_report import report
        report(s)
        return
    allocated(s, args.phase, args.binding)


def allocated(s, phase, binding, *, clean_fn=clean, model_loader=None):
    from beyond_consensus.models.transformers_backend import require_allocation
    require_allocation()
    folder=OUT/phase
    schedule=p.load(folder/'schedule.json')
    require(digest(schedule)==binding and schedule['scope']==digest(s) and schedule['phase']==phase,'schedule binding')
    for _ in range(60):
        if (folder/'submission.json').exists():
            break
        time.sleep(1)
    require(p.load(folder/'submission.json')==dict(scope=binding,job=os.environ['SLURM_ARRAY_JOB_ID']),'scheduler identity')
    j=int(os.environ['SLURM_ARRAY_TASK_ID'])
    require(0<=j<len(schedule['shards']),'array index')
    sys.path.insert(0,str(OUT.parent.parent/'envs/phase1-sft-peft/lib/python3.12/site-packages'))
    import torch
    require(torch.cuda.device_count()==1 and torch.cuda.get_device_properties(0).total_memory>=80000000000,'GPU qualification')
    probe = torch.ones(1, device='cuda:0')
    torch.cuda.synchronize()
    del probe
    model = model_loader() if model_loader else tuned.bound()[1]
    require(digest(model)==s['model'],'model binding')
    ds,n,indices=schedule['shards'][j]
    fn=clean_fn if phase=='clean' else repairs
    fn(s,model,ds,n,indices)
    atomic_json(folder/f'complete-{j}.json',digest(s))


if __name__=='__main__':
    main()
