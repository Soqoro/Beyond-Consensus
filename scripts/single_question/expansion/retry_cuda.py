"""Resume pristine CUDA-startup failures of the expanded repair array."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time

BASE = Path('/dataset/suaq0001/beyond-consensus/diagnostics')
LAUNCHER = BASE/'expanded-launcher-8a3502e'
sys.path.insert(0, str(LAUNCHER))
import expanded as e

OLD = '1133086'
SCOPE = '7a3edf768f5e32dae19084cfe3aa88c4f8e66c35543aead54ae069485b3fbce8'
REPAIR = e.OUT/'repair'
HOME = e.OUT/'cuda-startup-continuation'
SELF = Path(__file__).resolve()
ERROR = 'CUDA-capable device(s) is/are busy or unavailable'
PARTITIONS = {'HPCAIq','NA100q','PA10080q','NH100q'}
h = e.p.history


def inputs():
    s = e.p.load(e.OUT/'scope.json')
    schedule = e.p.load(REPAIR/'schedule.json')
    e.require(e.digest(s)==SCOPE and s['implementation']==e.code(),'clean scope/code')
    e.require(schedule['scope']==SCOPE and schedule['phase']=='repair' and
              e.p.load(REPAIR/'submission.json')==dict(job=OLD,scope=e.digest(schedule)), 'original repair array')
    return s,schedule


def pristine(shard):
    ds,n,indices=shard
    return all(not (REPAIR/f'{ds}-{n}'/f'{arm}-{i}').exists() for i in indices for arm in e.ARMS)


def scan(schedule):
    info=h.command(['sacct','-X','-n','-P','-j',OLD,'-o','JobID%45,State%32,ExitCode,Partition,NodeList%120'])
    rows={}
    for line in info.splitlines():
        fields=line.rstrip('|').split('|')
        if len(fields)!=5:
            continue
        m=re.fullmatch(OLD+r'_(\d+)',fields[0].strip())
        if m:
            rows[int(m[1])]=[x.strip() for x in fields[1:]]
    e.require(set(rows)==set(range(len(schedule['shards']))),'original per-element accounting incomplete')
    retry=[]
    held=[]
    good,bad=Counter(),Counter()
    for j,shard in enumerate(schedule['shards']):
        state,exitcode,part,node=rows[j]
        dest=REPAIR/f'complete-{j}.json'
        if state=='COMPLETED' and exitcode=='0:0':
            e.require(e.p.load(dest)==SCOPE,'completed original shard receipt')
            good[part,node]+=1
        elif state=='FAILED' and exitcode=='1:0':
            bad[part,node]+=1
            if dest.exists():
                e.require(e.p.load(dest)==SCOPE,'completion scope')
                continue
            log=REPAIR/f'slurm-{OLD}_{j}.log'
            if pristine(shard) and log.is_file() and ERROR in log.read_text(errors='replace'):
                retry.append(j)
            else:
                held.append(j)
        else:
            raise ValueError(f'Unexpected original Slurm state {j}: {state} {exitcode}')
    print('Original completed / failed by partition and node:',flush=True)
    for k in sorted(good.keys()|bad.keys()):
        print(*k,good[k],bad[k])
    print('Retryable:',len(retry),' Held for ledger review:',held,flush=True)
    candidates=[k for k in good if k[0] in PARTITIONS and re.fullmatch(r'[\w-]+',k[1])]
    e.require(candidates,'no original successful allocation with known host/partition')
    target=min(candidates,key=lambda k:(bad[k]/(bad[k]+good[k]),-good[k],k))
    return retry,target


def submit(stage,schedule):
    e.require(not os.environ.get('SLURM_JOB_ID'),'submit from login terminal')
    folder=HOME/stage
    folder.mkdir(parents=True,exist_ok=True)
    reg=h.registry_root()
    with e.directory_lock(reg/'.submission.lock'):
        if (folder/'submission.json').exists():
            print('Existing array:',e.p.load(folder/'submission.json')['job'])
            return
        retry,(part,node)=scan(schedule)
        if not retry:
            print('No pristine missing shards.')
            return
        if stage=='canary':
            retry=retry[:1]
        else:
            prior=e.p.load(HOME/'canary'/'scope.json')
            j,=prior['indices']
            e.require(e.p.load(REPAIR/f'complete-{j}.json')==SCOPE,'canary must complete first')
            part,node=prior['partition'],prior['node']
        slots=min(4,len(retry))
        binding=dict(stage=stage,scope=SCOPE,schedule=e.digest(schedule),indices=retry,
                     original=OLD,node=node,partition=part,slots=slots,script=e.file_hash(SELF))
        key=e.digest(binding)
        statefile=reg/'registry.json'
        state=e.p.load(statefile)
        h.guard(state)
        e.require(not any(r.get('manifest_hash')==key for r in state.get('jobs',[])+state.get('completed_jobs',[])),'scope already registered')
        wrap=shlex.join([sys.executable,'-I','-B',str(SELF),'allocated',stage,key])
        argv=['sbatch','--parsable',f'--array=0-{len(retry)-1}%{slots}',f'--partition={part}',f'--nodelist={node}',
              '--gres=gpu:1','--cpus-per-task=4','--mem=128G','--time=08:00:00','--no-requeue',
              '--job-name=bc-repair-retry','--output='+str(folder/'slurm-%A_%a.log'),'--wrap='+wrap]
        h.command(['sbatch','--test-only',*argv[1:]])
        e.p.save_once(folder/'scope.json',binding)
        state['uncertain_submission']=dict(manifest_hash=key,snapshot=str(SELF))
        e.atomic_json(statefile,state)
        job=h.command(argv).strip().split(';')[0]
        e.require(re.fullmatch(r'\d+',job),'unexpected sbatch response')
        state['completed_jobs']=(state.get('completed_jobs',[])+state.get('jobs',[]))[-100:]
        state.update(uncertain_submission=None,jobs=[dict(job_id=job,manifest_hash=key,snapshot=str(SELF),
                     output=str(folder),concurrency=slots,physical_gpus_per_job=1,reserved_physical_gpus=slots,
                     mode='expanded-repair-cuda-'+stage)])
        e.atomic_json(statefile,state)
        e.atomic_json(folder/'submission.json',dict(scope=key,job=job))
        print(f'{stage}: Slurm {job}, {len(retry)} original elements on {part}/{node}',flush=True)


def allocated(stage,key,s,schedule):
    from beyond_consensus.models.transformers_backend import require_allocation
    require_allocation()
    folder=HOME/stage
    b=e.p.load(folder/'scope.json')
    for _ in range(60):
        if (folder/'submission.json').exists():
            break
        time.sleep(1)
    e.require(e.digest(b)==key and b['schedule']==e.digest(schedule) and b['scope']==SCOPE and b['script']==e.file_hash(SELF)
              and e.p.load(folder/'submission.json')==dict(scope=key,job=os.environ['SLURM_ARRAY_JOB_ID']),'retry receipt')
    idx=int(os.environ['SLURM_ARRAY_TASK_ID'])
    e.require(0<=idx<len(b['indices']),'array index')
    j=b['indices'][idx]
    shard=schedule['shards'][j]
    e.require(not (REPAIR/f'complete-{j}.json').exists() and pristine(shard),'prior work exists')
    sys.path.insert(0,str(BASE.parent/'envs/phase1-sft-peft/lib/python3.12/site-packages'))
    import torch
    e.require(torch.cuda.device_count()==1 and torch.cuda.get_device_properties(0).total_memory>=80000000000,'GPU qualification')
    probe=torch.ones(1,device='cuda:0')
    torch.cuda.synchronize()
    del probe
    _,model,_=e.tuned.bound()
    e.require(e.digest(model)==s['model'],'frozen model')
    e.repairs(s,model,*shard)
    e.atomic_json(REPAIR/f'complete-{j}.json',SCOPE)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('canary','remaining','inspect','allocated'))
    parser.add_argument('params',nargs='*')
    args=parser.parse_args()
    s,schedule=inputs()
    if args.action=='allocated':
        allocated(*args.params,s,schedule)
    elif args.action=='inspect':
        scan(schedule)
    else:
        submit(args.action,schedule)
