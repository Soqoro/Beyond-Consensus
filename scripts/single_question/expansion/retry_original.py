"""Retry the original-7B repair shards that failed at CUDA startup in array 1135391."""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import shlex
import sys
import time

ENTRY = Path(__file__).resolve()
sys.path.insert(0, str(ENTRY.parent))
import original_qwen as original

ARRAY = '1135391'
SCOPE = 'c65a0c4feac0e2f510d1b7ee7368868f321ec93422f2ae091459f59b3875cf3d'
PARTITION = 'HPCAIq'
NODE = 'node14'
ERROR = 'torch.AcceleratorError: CUDA error: CUDA-capable device(s) is/are busy or unavailable'
PROBE = "probe = torch.ones(1, device='cuda:0')"


def load_run(e):
    e.OUT = e.old.OUT.parent/original.NAME
    e.ARMS = (original.ARM,)
    scope = e.p.load(e.OUT/'scope.json')
    e.require(e.digest(scope) == SCOPE and scope['implementation'] == original.implementation(e)
              and scope['parent_runtime'] == e.code(original.RUNTIME), 'original scope or runtime changed')
    repair = e.OUT/'repair'
    schedule = e.p.load(repair/'schedule.json')
    e.require(schedule['phase'] == 'repair' and schedule['scope'] == SCOPE and
              e.p.load(repair/'submission.json') == dict(scope=e.digest(schedule), job=ARRAY),
              'original repair schedule or submission changed')
    return scope, schedule


def untouched(e, j, shard):
    ds, n, indices = shard
    repair = e.OUT/'repair'
    paths = [repair/f'complete-{j}.json',
             *(repair/f'{ds}-{n}'/f'{original.ARM}-{i}' for i in indices)]
    return all(not os.path.lexists(path) for path in paths)


def candidates(e, schedule):
    repair = e.OUT/'repair'
    accounting = e.p.history.command(['sacct', '-X', '-n', '-P', '-j', ARRAY, '-o',
                                      'JobID%45,State%32,ExitCode,Partition,NodeList%100'])
    records = {}
    for line in accounting.splitlines():
        fields = [v.strip() for v in line.strip().rstrip('|').split('|')]
        match = re.fullmatch(ARRAY + r'_(\d+)', fields[0])
        if match:
            j = int(match[1])
            e.require(len(fields) == 5 and j not in records, 'unexpected accounting row')
            records[j] = fields[1:]
    shards = schedule['shards']
    e.require(records.keys() == set(range(len(shards))), 'incomplete original Slurm accounting')
    selected, held = [], []
    successful_nodes = Counter()
    for j, shard in enumerate(shards):
        state, code, partition, node = records[j]
        receipt = repair/f'complete-{j}.json'
        if receipt.exists():
            e.require(e.p.load(receipt) == SCOPE, f'foreign completion receipt at {j}')
            if (state, code) == ('COMPLETED', '0:0'):
                successful_nodes[partition,node] += 1
            continue
        if (state, code, partition, node) == ('FAILED', '1:0', 'NA100q', 'node01') and untouched(e,j,shard):
            log = repair/f'slurm-{ARRAY}_{j}.log'
            if log.is_file():
                lines = [line.strip() for line in log.read_text(errors='replace').splitlines()]
                if PROBE in lines and ERROR in lines and lines.index(PROBE) < lines.index(ERROR):
                    selected.append(j)
                    continue
        held.append(j)
    if held:
        print('Held for ledger/log review:', held, flush=True)
    if selected:
        e.require(successful_nodes[PARTITION,NODE] > 0, 'no successful original allocation on target node')
    return selected


def verify_binding(e, binding, schedule):
    e.require(binding['script'] == e.file_hash(ENTRY) and binding['scope'] == SCOPE and
              binding['schedule'] == e.digest(schedule) and binding['original_job'] == ARRAY,
              'retry binding changed')


def submit(e, scope, schedule, folder):
    e.require(not os.environ.get('SLURM_JOB_ID'), 'submit from the login terminal')
    h = e.p.history
    registry = h.registry_root()
    with e.directory_lock(registry/'.submission.lock'):
        metadata = folder/'binding.json'
        receipt = folder/'submission.json'
        statefile = registry/'registry.json'
        state = e.p.load(statefile)
        previous = state.get('completed_jobs', []) + state.get('jobs', [])
        if metadata.exists() or receipt.exists():
            saved = e.p.load(metadata)
            verify_binding(e, saved, schedule)
            saved_key = e.digest(saved)
            if receipt.exists():
                record = e.p.load(receipt)
                e.require(record['scope'] == saved_key, 'retry submission binding')
                print('Existing retry array:', record['job'])
                return
            registered = [r for r in previous if r.get('manifest_hash') == saved_key]
            if registered:
                e.require(len(registered) == 1 and registered[0].get('output') == str(folder),
                          'ambiguous registered retry')
                job = registered[0]['job_id']
                e.atomic_json(receipt, dict(job=job, scope=saved_key))
                print('Recovered registered retry array:', job)
                return
        indices = candidates(e, schedule)
        if not indices:
            print('No eligible missing shards.')
            return
        slots = min(scope['parallelism'], len(indices))
        owners = sum(schedule['shards'][j][1] * len(schedule['shards'][j][2]) for j in indices)
        binding = dict(original_job=ARRAY, scope=SCOPE, schedule=e.digest(schedule), indices=indices,
                       owner_losses=owners, partition=PARTITION, node=NODE, concurrency=slots,
                       script=e.file_hash(ENTRY))
        key = e.digest(binding)
        print(f'{len(indices)} original shards, {owners} owner losses, up to {slots} GPUs on {PARTITION}/{NODE}', flush=True)
        h.guard(state, allow_accounted_overlap=True, requested_gpus=slots)
        registered = {r['job_id'] for r in state.get('jobs', [])}
        if registered:
            live = {j.split('_')[0] for j in e.old.active_gpu_jobs()}
            e.require(registered.isdisjoint(live), 'a registered campaign is still active')
        e.require(all(r.get('manifest_hash') != key for r in previous), 'already registered; check existing receipt')
        e.p.save_once(metadata, binding)
        wrap = shlex.join([sys.executable, '-I', '-B', str(ENTRY), 'allocated', key])
        argv = ['sbatch', '--parsable', f'--array=0-{len(indices)-1}%{slots}', '--job-name=bc-repair-7b',
                f'--partition={PARTITION}', f'--nodelist={NODE}', '--nodes=1', '--gres=gpu:1',
                '--cpus-per-task=4', '--mem=128G', '--time=08:00:00', '--no-requeue',
                '--output='+str(folder/'slurm-%A_%a.log'), '--wrap='+wrap]
        h.command(['sbatch','--test-only',*argv[1:]])
        state['uncertain_submission'] = dict(manifest_hash=key, snapshot=str(ENTRY))
        e.atomic_json(statefile, state)
        job = h.command(argv).strip().split(';')[0]
        e.require(re.fullmatch(r'\d+', job), 'unexpected sbatch response')
        state.update(completed_jobs=previous[-100:], uncertain_submission=None, jobs=[
            dict(job_id=job, manifest_hash=key, snapshot=str(ENTRY), output=str(folder),
                 concurrency=slots, physical_gpus_per_job=1, reserved_physical_gpus=slots,
                 mode=scope['protocol']+'/repair-cuda-retry')])
        e.atomic_json(statefile,state)
        e.atomic_json(receipt,dict(job=job,scope=key))
        print(f'Repair retry array {job}. Logs: {folder}/slurm-{job}_*.log', flush=True)


def allocated(e, scope, schedule, folder, key):
    from beyond_consensus.models.transformers_backend import require_allocation
    require_allocation()
    binding = e.p.load(folder/'binding.json')
    verify_binding(e, binding, schedule)
    e.require(e.digest(binding) == key, 'retry allocation binding')
    receipt = folder/'submission.json'
    for _ in range(60):
        if receipt.is_file():
            break
        time.sleep(1)
    e.require(e.p.load(receipt) == dict(scope=key,job=os.environ['SLURM_ARRAY_JOB_ID']) and
              os.environ['SLURM_JOB_NODELIST'] == NODE, 'retry array identity or placement')
    slot = int(os.environ['SLURM_ARRAY_TASK_ID'])
    e.require(0 <= slot < len(binding['indices']), 'retry index')
    j = binding['indices'][slot]
    shard = schedule['shards'][j]
    e.require(untouched(e,j,shard), f'work or completion already exists at original index {j}')
    sys.path.insert(0,str(e.OUT.parent.parent/'envs/phase1-sft-peft/lib/python3.12/site-packages'))
    import torch
    e.require(torch.cuda.device_count() == 1 and torch.cuda.get_device_properties(0).total_memory >= 80000000000,
              'one GPU with at least 80 GB required')
    probe = torch.ones(1, device='cuda:0')
    torch.cuda.synchronize()
    del probe
    e.repairs(scope, original.model_inventory(e, scope), *shard)
    e.atomic_json(e.OUT/'repair'/f'complete-{j}.json', SCOPE)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    cli = parser.add_subparsers(dest='action', required=True)
    cli.add_parser('submit')
    cli.add_parser('allocated').add_argument('binding')
    args = parser.parse_args()
    e, _ = original.runtime()
    scope, schedule = load_run(e)
    folder = e.OUT/f'repair-retry-{ARRAY}'
    if args.action == 'submit':
        submit(e, scope, schedule, folder)
    else:
        allocated(e, scope, schedule, folder, args.binding)


if __name__ == '__main__':
    main()
