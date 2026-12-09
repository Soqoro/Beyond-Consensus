"""Hosted Gemini planning with the expanded Experiment D workers and owner-loss protocol."""
import argparse
from collections import Counter
import fcntl
import getpass
import json
import os
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gemini_api as api
import original_qwen as original

NAME = 'expanded-gemini-three-benchmarks-v1'
ARM = 'gemini_argon'
PARENT = 'c65a0c4feac0e2f510d1b7ee7368868f321ec93422f2ae091459f59b3875cf3d'
CONTROLS = (original.ARM, *original.REFERENCES)
SERVICE_ERRORS = {'http_error', 'delivery_unknown', 'malformed_response'}


def implementation(e):
    return e.digest([original.implementation(e), e.file_hash(HERE/'gemini.py'), e.file_hash(HERE/'gemini_api.py')])


def inputs(e):
    root = e.old.OUT.parent/original.NAME
    parent = e.p.load(root/'scope.json')
    history = e.p.load(root/'results.json')
    e.require(e.digest(parent) == history['scope'] == PARENT and history['final'] is True and
              parent['implementation'] == original.implementation(e) and parent['parent_runtime'] == e.code(original.RUNTIME),
              'graded original-Qwen cohort and runtime')
    grades = e.p.load(e.old.OUT.parent/'step640-27b-expanded-v1'/'math-judgments.json')
    e.require(e.digest(grades) == parent['reference_judgments'], 'expanded math grades')
    more = e.p.load(root/'math-judgments.json')
    e.require(more['scope_digest'] == PARENT and more['reviewer'].strip() and more['kind'] in ('human', 'AI-assisted')
              and all(type(v) is bool and grades['artifacts'].get(k, v) == v for k, v in more['artifacts'].items()),
              'original math grades')
    return parent, history, grades['artifacts'] | more['artifacts']


def cases(e, s):
    for ds, n, indices in e.cells(s):
        for i in indices:
            yield ds, n, i, f'{ds}/{n}/{i}'


def payload(e, s, ds, n, i):
    public = s['sources'][ds][i]
    return api.body(e.old.experiment.request(ds, public, n), e.p.OUTPUT)


def build_scope(e, parent, history, grades, metadata):
    s = dict(protocol=NAME, parent=PARENT, implementation=implementation(e),
             parent_runtime=parent['parent_runtime'], model=parent['model'], worker_revision=parent['worker_revision'],
             sources=parent['sources'], evaluators=parent['evaluators'], sizes=parent['sizes'], arms=[ARM],
             planner=api.MODEL, endpoint=api.URL, metadata=metadata, reference_results=e.digest(history),
             inherited_grades=e.digest(grades), parallelism=3, partitions='HPCAIq', account_external_gpu_job=True,
             planner_calls=805, planner_output_limit=e.p.OUTPUT, clean_worker_call_cap=5635,
             clean_token_cap=5635*16384)
    e.require({ds:len(v) for ds,v in s['sources'].items()} == original.COUNTS and
              s['sizes'] == list(original.SIZES) and parent['clean_worker_call_cap'] == 5635, 'retained design')
    expected = {(ds,n,src['id']) for ds,rr in s['sources'].items() for n in s['sizes'] for src in rr}
    e.require(len(history['rows']) == len(expected) == 805 and {original.row_key(r) for r in history['rows']} == expected
              and all(type(r[a]['robust']) is bool and type(r[a]['correct']) is bool for r in history['rows'] for a in CONTROLS),
              'final three-planner reference rows')
    s['requests'] = {k:e.digest(payload(e,s,ds,n,i)) for ds,n,i,k in cases(e,s)}
    e.require(len(s['requests']) == s['planner_calls'] and metadata['name'] == 'models/'+api.MODEL and
              metadata['outputTokenLimit'] >= e.p.OUTPUT, 'hosted endpoint or plan count')
    return s


def hosted_plans(e, s):
    credential = api.key()
    e.require(api.metadata() == s['metadata'], 'Gemini model metadata changed since prepare')
    scope = e.digest(s)
    ledger = {}
    # The advisory lock expires on process death. A persisted reservation is never replayed.
    with (e.OUT/'planner.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for ds, n, i, k in cases(e,s):
            body = payload(e,s,ds,n,i)
            request_hash = e.digest(body)
            e.require(request_hash == s['requests'][k], 'planner prompt binding')
            folder = e.work(ds,n,i,ARM)/'proposal'
            folder.mkdir(parents=True, exist_ok=True)
            claim, receipt = folder/'reservation.json', folder/'result.json'
            binding = dict(scope=scope, case=k, request_digest=request_hash)
            reservation = dict(binding, reserved=e.p.OUTPUT, unit='provider output token ceiling')
            fresh = not claim.is_file()
            if fresh:
                e.require(not receipt.exists(), 'proposal without reservation')
            e.p.save_once(claim, reservation)
            if receipt.is_file():
                row = e.p.load(receipt)
            else:
                if fresh:
                    row = api.generate(body, credential)
                else:
                    row = dict(outcome='delivery_unknown', raw='', boundary_valid=False, reason='interrupted after reservation')
                row.update(binding)
                e.atomic_json(receipt,row)
            e.require(all(row.get(a) == v for a,v in binding.items()), 'hosted receipt binding')
            ledger[k] = e.digest(row)
            if fresh and (row['outcome'] in SERVICE_ERRORS):
                raise RuntimeError(f"Saved {k}: {row['outcome']} {row.get('http_status','')}. "
                                   "Check service/access, then resume plan. This case will not be resent.")
            if len(ledger) % 25 == 0:
                print(f'{len(ledger)}/{s["planner_calls"]} planner receipts',flush=True)
        e.require(len(ledger) == s['planner_calls'], 'incomplete planner ledger')
        e.p.save_once(e.OUT/'proposals.json',dict(scope=scope,receipts=ledger))
    print(f'{len(ledger)} hosted proposals accounted for.',flush=True)


def clean(e, s, model, ds, n, indices):
    scope = e.digest(s)
    seal = e.p.load(e.OUT/'proposals.json')
    e.require(seal['scope'] == scope, 'planner ledger scope')
    plans = []
    for i in indices:
        folder = e.work(ds,n,i,ARM)
        k = f'{ds}/{n}/{i}'
        obs = e.p.load(folder/'proposal/result.json')
        e.require(e.digest(obs) == seal['receipts'][k] and obs['scope'] == scope and
                  obs['case'] == k and obs['request_digest'] == s['requests'][k], 'sealed planner response')
        if obs['outcome'] in SERVICE_ERRORS:
            e.atomic_json(folder/'execution.json',dict(status='provider_error', reason=obs['outcome']))
            continue
        try:
            e.require(obs['boundary_valid'], 'provider generation boundary')
            plan = e.decode(obs['raw'])
            e.old.experiment.validate(plan,n)
        except (e.Invalid, ValueError, TypeError, KeyError) as exc:
            e.atomic_json(folder/'execution.json',dict(status='invalid_plan', reason=str(exc)))
            continue
        e.p.save_once(folder/'plan.json', plan)
        plans.append((i, folder, plan))
    if plans:
        with e.p.model_at(model,1) as (worker,tok):
            tr = e.transport(tok,worker,ds,n,model)
            for i, folder, plan in plans:
                key = e.digest([scope, ds, n, folder.name, plan])
                journal = e.p.SlotJournal(folder,tr,key,n+2)
                result = e.old.experiment.execute(journal,ds,s['sources'][ds][i],n,plan)
                e.atomic_json(folder/'execution.json',dict(result,usage=journal.snapshot()['totals']))


def write_report(e, report, s, history, grades):
    rows, pending = report.collect_rows(s,arms=(ARM,),output=e.OUT,case_path=e.work,inherited=grades)
    past = {original.row_key(r):r for r in history['rows']}
    e.require(len(past) == len(history['rows']) == len(rows) == s['planner_calls'], 'reference cohort size')
    versions, outcomes = Counter(), Counter()
    receipts = 0
    for (ds,n,i,k), r in zip(cases(e,s), rows, strict=True):
        key = (ds,n,s['sources'][ds][i]['id'])
        e.require(key == original.row_key(r) and key in past, 'reference join')
        match = past.pop(key)
        r.update({a:match[a] for a in CONTROLS})
        path = e.work(ds,n,i,ARM)/'proposal/result.json'
        obs = e.p.load(path) if path.is_file() else {}
        if obs:
            e.require(obs['request_digest'] == s['requests'][k] and obs['case'] == k, 'report receipt binding')
            receipts += 1
            outcomes[obs['outcome']] += 1
            if obs.get('model_version'):
                versions[obs['model_version']] += 1
        r[ARM].update(provider_outcome=obs.get('outcome'), provider_finish=obs.get('finish'),
                      provider_http_status=obs.get('http_status'), model_version=obs.get('model_version'),
                      usage_known='input_tokens' in obs and 'output_tokens' in obs)
    tables = {}
    for dataset in ('all', *s['sources']):
        for size in ('all', *s['sizes']):
            rr = [r for r in rows if dataset in ('all',r['dataset']) and size in ('all',r['n'])]
            table = {}
            for other in CONTROLS:
                pair = (ARM, other)
                stats = report.stats(rr,arms=pair)
                own = stats['arms'][ARM]
                own['valid'] -= own['status_counts'].get('provider_error',0)
                own['known_planner_tokens'] = own['planner_tokens']
                own['unmetered_attempts'] = sum(r[ARM]['provider_outcome'] is not None and not r[ARM]['usage_known'] for r in rr)
                if own['unmetered_attempts'] or any(r[ARM]['provider_outcome'] is None for r in rr):
                    own['planner_tokens'] = None
                stats.update(original.matched(rr,pair))
                if stats['cases'] and all(r[a]['robust'] is not None for r in rr for a in pair):
                    stats['saving_interval'] = report.interval(rr,arms=pair)
                table['__vs__'.join(pair)] = stats
            table['all_four'] = original.matched(rr,(ARM,*CONTROLS))
            tables[f'{dataset}/{size}'] = table
    scope = e.digest(s)
    clean_count = len(e.cells(s))
    completed = [r for r in rows if r[ARM]['status']=='completed']
    def receipt_count(phase,n):
        paths = [e.OUT/phase/f'complete-{j}.json' for j in range(n)]
        return sum(p.is_file() and e.p.load(p)==scope for p in paths)
    coverage = dict(planner_receipts=receipts, provider_outcomes=dict(outcomes), model_versions=dict(versions),
                    clean_receipts=receipt_count('clean',clean_count), clean_shards=clean_count,
                    repair_receipts=receipt_count('repair',len(completed)), repair_shards=len(completed),
                    expected_incidents=sum(r['n'] for r in completed), owner_receipts=sum(len(r[ARM]['owners']) for r in rows),
                    pending_math=len(pending))
    final = (receipts == s['planner_calls'] and coverage['clean_receipts'] == clean_count and
             coverage['repair_receipts'] == len(completed) and coverage['expected_incidents'] == coverage['owner_receipts']
             and not pending and all(r[ARM]['robust'] is not None and not r[ARM]['unresolved_reserved'] for r in rows))
    for r in rows:
        own = r[ARM]
        own['known_planner_tokens'] = own['planner_tokens']
        if not own['usage_known']:
            own['planner_tokens'] = None
    if len(versions)>1:
        print('Google reported multiple model versions. Interpret the pooled arm as an endpoint comparison.',flush=True)
    e.atomic_json(e.OUT/'math-review.private.json', dict(scope_digest=scope,records=list(pending.values())))
    e.atomic_json(e.OUT/'results.json', dict(scope=scope,final=final,coverage=coverage,rows=rows,summary=tables))
    print(json.dumps(dict(final=final,**coverage)))
    print(e.OUT/'results.json')


def submit(e, s, phase):
    seal = e.p.load(e.OUT/'proposals.json')
    e.require(seal['scope']==e.digest(s) and seal['receipts'].keys()==s['requests'].keys(),
              'complete hosted proposal ledger required')
    os.environ.pop('GEMINI_API_KEY',None)
    e.submit(s,phase,entry=Path(__file__).resolve(),partitions=s['partitions'])


def wait_phase(e, s, phase):
    from beyond_consensus.experiments.cluster import terminal_accounting
    folder = e.OUT/phase
    receipt = folder/'submission.json'
    if not receipt.exists():
        e.require(phase == 'repair' and not e.schedules(s,phase), 'missing Slurm submission')
        return
    schedule = e.p.load(folder/'schedule.json')
    job = e.p.load(receipt)
    scope = e.digest(s)
    e.require(schedule['phase'] == phase and schedule['scope'] == scope and job['scope'] == e.digest(schedule),
              'Slurm schedule binding')
    h = e.p.history
    missing_checks = 0
    while True:
        queued = h.command(['squeue','--noheader','--user',getpass.getuser(),'--format=%F']).splitlines()
        if job['job'] not in {j.strip() for j in queued} and terminal_accounting(job['job']):
            missing = []
            for i in range(len(schedule['shards'])):
                path = folder/f'complete-{i}.json'
                if not path.exists():
                    missing.append(i)
                else:
                    e.require(e.p.load(path)==scope, 'completion receipt scope')
            if not missing:
                print(f"{phase} array {job['job']} verified",flush=True)
                return
            missing_checks += 1
            if missing_checks >= 3:
                raise RuntimeError(f"{phase} array {job['job']} ended with missing receipts: {missing}. Inspect {folder}.")
        else:
            missing_checks = 0
        time.sleep(45)


def main():
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    subs = cli.add_subparsers(dest='action',required=True)
    for name in ('prepare','plan','drive','report'):
        subs.add_parser(name)
    for name in ('submit','allocated'):
        sub = subs.add_parser(name)
        sub.add_argument('phase',choices=('clean','repair'))
        if name=='allocated':
            sub.add_argument('binding')
    args = cli.parse_args()
    e, report = original.runtime()
    e.OUT = e.old.OUT.parent/NAME
    e.ARMS = (ARM,)
    path = e.OUT/'scope.json'
    if args.action == 'prepare':
        e.OUT.mkdir(exist_ok=True)
        parent,history,grades = inputs(e)
        s = build_scope(e,parent,history,grades,api.metadata())
        original.model_inventory(e,s)
        e.p.save_once(path,s)
        print(json.dumps(dict(scope=e.digest(s), model=api.MODEL, sources=original.COUNTS, planner_calls=s['planner_calls'],
                              clean_shards=len(e.cells(s)), clean_worker_call_cap=s['clean_worker_call_cap'], concurrent_gpus=s['parallelism'])))
        return
    s = e.p.load(path)
    e.require(s['protocol']==NAME and s['parent']==PARENT and s['implementation']==implementation(e) and
              s['parent_runtime']==e.code(original.RUNTIME), 'frozen runtime or Gemini scope changed')
    if args.action == 'allocated':
        e.allocated(s,args.phase,args.binding,clean_fn=lambda *args: clean(e,*args),model_loader=lambda:original.model_inventory(e,s))
        return
    parent,history,grades = inputs(e)
    e.require(s == build_scope(e,parent,history,grades,s['metadata']), 'prepared scope changed')
    if args.action in ('plan','drive'):
        e.require(not os.environ.get('SLURM_JOB_ID'), 'the driver runs from the login terminal')
        if not (e.OUT/'proposals.json').exists():
            hosted_plans(e,s)
        if args.action == 'drive':
            for phase in ('clean','repair'):
                submit(e,s,phase)
                wait_phase(e,s,phase)
            write_report(e,report,s,history,grades)
    elif args.action == 'submit':
        submit(e,s,args.phase)
    else:
        write_report(e,report,s,history,grades)


if __name__ == '__main__':
    main()
