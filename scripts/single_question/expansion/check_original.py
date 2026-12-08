"""Run offline controls against the deployed or locally unpacked parent runtime."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import original_qwen as follow
import retry_original as retry


class Controls(unittest.TestCase):
    def test_three_dataset_projection_and_hashes(self):
        sources = {ds: [dict(id=f'{ds}/{i}', problem='Fixture') for i in range(count)]
                   for ds, count in (follow.COUNTS | {'aime2026': 15}).items()}
        fit = {f"{idx}/{n}/{ds}/{r['id']}": f"fixture-{idx}"
               for ds, rows in sources.items() for r in rows for idx in (0, 1) for n in follow.SIZES}
        parent = dict(sources=sources, sizes=list(follow.SIZES), fit=fit, model='fixture',
                      evaluators=dict.fromkeys(sources, {}), implementation=e.code(follow.RUNTIME))
        base = dict(planned=910, finished=910, all_owner_unknown=0, unresolved_reservations=0)
        with patch.object(follow, 'PARENT', e.digest(parent)):
            results = dict(scope=follow.PARENT, summary={'all/all': {'arms': dict.fromkeys(follow.REFERENCES, base)}})
            grades = dict(scope_digest=follow.PARENT, reviewer='control', kind='human', artifacts={})
            s = follow.build_scope(e, parent, results, grades)
            self.assertEqual(set(s['sources']), set(follow.COUNTS))
            self.assertEqual(len(e.cells(s)), 161)
            self.assertEqual(s['parallelism'], 3)
            self.assertTrue(s['account_external_gpu_job'])
            self.assertEqual(sum(len(ids)*(n+2) for ds,n,ids in e.cells(s)), s['clean_worker_call_cap'])
            self.assertEqual(len(s['fit']), 805)
            self.assertEqual(set(s['fit'].values()), {'fixture-0'})
            self.assertIsNone(s['adapter'])
            with self.assertRaises(e.Invalid):
                follow.build_scope(e, parent, dict(results, scope='other'), grades)

    def test_original_weights_and_distinct_worker(self):
        n = 2
        plan = {'tasks': [dict(owner=i%2, parents=[i-1] if i else [], responsibility='Fixture')
                          for i in range(n+2)]}
        src = dict(id='fixture', problem='Fixture')
        s = dict(sources={'math500':[src]}, fit={'0/2/math500/fixture':e.digest([42])})
        loaded = []
        @contextmanager
        def load(model, idx, tuned=False):
            loaded.append((idx, tuned))
            yield str(idx), 'tok'
        def call(planner, tok, req, grammar, dest):
            self.assertEqual(planner, '0')
            self.assertEqual(req['source'], src)
            self.assertEqual(req, e.old.experiment.request('math500',src,n))
            return dict(boundary_valid=True, raw=e.json.dumps(plan))
        class Journal:
            def __init__(self, folder, tr, key, m):
                self.calls = 0
            def invoke(self, req, slot, event):
                names = req['payload']['required_string_fields']
                self.calls += 1
                return {'observation':dict(finish_reason='eos', final_text=e.json.dumps(dict.fromkeys(names,'1')))}
            def snapshot(self):
                return dict(totals=dict(actual_tokens=self.calls*17))
        with tempfile.TemporaryDirectory() as tmp, patch.object(e,'OUT',Path(tmp)), patch.object(e,'ARMS',(follow.ARM,)), \
             patch.object(e.p,'model_at',load), patch.object(e.p,'render',return_value=[42]), \
             patch.object(e.p,'planner_call',side_effect=call), patch.object(e,'transport',return_value='worker') as tr, \
             patch.object(e.p,'SlotJournal',Journal):
            follow.clean_original(e,s,{},'math500',2,[0])
            self.assertEqual(loaded, [(0,False), (1,False)])
            self.assertEqual(tr.call_args.args[1], '1')
            row = e.p.load(e.work('math500',2,0,follow.ARM)/'execution.json')
            self.assertEqual((row['status'],row['usage']['actual_tokens']), ('completed',68))

    def test_repair_submission_and_receipt_directory(self):
        src = dict(id='fixture', problem='Fixture')
        s = dict(protocol='unit', sources={'math500':[src]*3}, parallelism=3, account_external_gpu_job=True)
        stage = [('math500',2,[0,1,2])]
        plan = {'tasks':[dict(owner=i%2,parents=[i-1] if i else [],responsibility='Unit') for i in range(4)]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(e,'OUT',Path(tmp)/'run'), \
             patch.object(e,'ARMS',(follow.ARM,)), patch.object(e,'cells',return_value=stage), \
             patch.object(e.p.history,'registry_root',return_value=Path(tmp)/'reg'), \
             patch.object(e.p.history,'guard'), patch.object(e.p.history,'command',return_value='42') as submit:
            case=e.work('math500',2,0,follow.ARM)
            e.atomic_json(Path(tmp)/'reg/registry.json',{})
            for i in stage[0][2]:
                dest=e.work('math500',2,i,follow.ARM)
                e.atomic_json(dest/'plan.json',plan)
                e.atomic_json(dest/'execution.json',dict(status='completed'))
            with self.assertRaises(e.Invalid):
                e.submit(s,'repair')
            e.atomic_json(e.OUT/'clean/complete-0.json',e.digest(s))
            e.submit(s,'repair',entry=Path(follow.__file__),partitions=follow.PARTITIONS)
            schedule=e.p.load(e.OUT/'repair/schedule.json')
            self.assertEqual(schedule['limits'], dict(incidents=6,worker_calls=21,token_cap=21*16384))
            self.assertEqual(e.p.load(e.OUT/'repair/submission.json')['job'],'42')
            self.assertFalse((case/'submission.json').exists())
            self.assertIn('--array=0-2%3',submit.call_args.args[0])
            self.assertIn(f'--partition={follow.PARTITIONS}',submit.call_args.args[0])
            self.assertIn(str(Path(follow.__file__)),submit.call_args.args[0][-1])
            e.submit(s,'repair',entry=Path(follow.__file__),partitions=follow.PARTITIONS)
            self.assertEqual(submit.call_count,2)  # One test-only and one live submission.

    def test_clean_external_gpu_accounting(self):
        from beyond_consensus.experiments import cluster
        from beyond_consensus.util import BCError
        s = dict(protocol='unit', sources={}, parallelism=3, account_external_gpu_job=True,
                 planner_calls=805, clean_worker_call_cap=5635, clean_token_cap=105512960)
        shards = [('math500', 2, [i]) for i in range(161)]
        external = '1134943'
        with tempfile.TemporaryDirectory() as tmp, patch.object(e, 'OUT', Path(tmp)), \
             patch.object(e, 'schedules', return_value=shards), \
             patch.object(e.p.history, 'registry_root', return_value=Path(tmp)/'reg'), \
             patch.object(e.p.history, 'command', return_value='42') as submit, \
             patch.object(cluster, 'command') as inspect:
            registry = Path(tmp)/'reg/registry.json'
            allocation = 2
            def scheduler(argv):
                if argv[0] == 'squeue':
                    return external
                if argv[0] == 'scontrol':
                    return f'JobId={external} ReqTRES=gres/gpu={allocation}'
                raise AssertionError(argv)
            inspect.side_effect = scheduler
            e.atomic_json(registry, {})
            with self.assertRaisesRegex(BCError, 'exceed four'):
                e.submit(s,'clean')
            allocation = 1
            e.atomic_json(registry, {'jobs':[dict(job_id=external)]})
            with self.assertRaisesRegex(e.Invalid, 'registered campaign'):
                e.submit(s,'clean')
            submit.assert_not_called()
            e.atomic_json(registry, {})
            e.submit(s,'clean')
            for call in submit.call_args_list:
                self.assertIn('--array=0-160%3', call.args[0])
                self.assertIn('--gres=gpu:1', call.args[0])
            job, = e.p.load(registry)['jobs']
            self.assertEqual((job['job_id'], job['concurrency'], job['reserved_physical_gpus']), ('42',3,3))
            self.assertEqual(e.p.load(e.OUT/'clean/submission.json')['job'], '42')

    def test_pairwise_vs_three_way_and_empty(self):
        a,b,c=(follow.ARM,*follow.REFERENCES)
        def success(tokens):
            return dict(robust=True,mean=sum(tokens)/len(tokens),owners=[dict(tokens=x) for x in tokens])
        x=success([2,6])
        y=success([8,10])
        failed=dict(robust=False,mean=None,owners=[])
        rows=[{a:x,b:y,c:failed},{a:failed,b:x,c:y}]
        self.assertEqual(follow.matched(rows,(a,b))['mean_worst_owner_tokens'][a],6)
        self.assertEqual(follow.matched(rows,(b,c))['cases'],1)
        for arms in [(a,c),(a,b,c)]:
            match=follow.matched(rows,arms)
            self.assertEqual(match['cases'],0)
            self.assertTrue(all(v is None for v in match['mean_tokens'].values()))

    def test_blinded_answer_and_owner_cost(self):
        src = dict(id='unit-1', problem='Synthetic MATH question')
        raw = e.json.dumps(dict(justification='Fixture',final_answer='other'))
        with tempfile.TemporaryDirectory() as tmp, patch.object(e,'OUT',Path(tmp)):
            path=Path(tmp)/'key.jsonl'
            path.write_text(e.json.dumps(dict(unique_id=src['id'], answer='gold'))+'\n')
            scope=dict(sources={'math500':[src]},evaluators={'math500':dict(path=str(path),sha256=e.file_hash(path))})
            folder=e.work('math500',2,0,follow.ARM)
            e.atomic_json(folder/'execution.json',dict(status='completed',terminal=raw,usage=dict(actual_tokens=30)))
            artifact=e.digest([src,raw])
            def collect(labels):
                return report.collect_rows(scope,arms=(follow.ARM,),output=e.OUT,case_path=e.work,inherited=labels)
            rows,pending=collect({})
            self.assertEqual(set(pending),{artifact})
            self.assertIsNone(rows[0][follow.ARM]['correct'])
            for o,tokens in enumerate([10,16]):
                rec=e.OUT/'repair'/folder.parent.name/folder.name/f'loss-{o}.result.json'
                e.atomic_json(rec,dict(owner=o,tokens=tokens,attempted_tokens=tokens,status='completed',complete=True,terminal=raw))
            rows,pending=collect({artifact:True})
            self.assertFalse(pending)
            self.assertEqual(len(rows),7)
            self.assertEqual((rows[0][follow.ARM]['robust'],rows[0][follow.ARM]['mean']), (True,13))
            self.assertIsNone(rows[-1][follow.ARM]['robust'])
            e.atomic_json(e.OUT/'math-judgments.json',dict(scope_digest=e.digest(scope),reviewer='control',
                                                         kind='human',artifacts={artifact:False}))
            with self.assertRaises(e.Invalid):
                collect({artifact:True})

    def test_row_join_and_unseen_owner_grade(self):
        metric=dict(robust=True,correct=True,status='completed',owners=[dict(owner=0),dict(owner=1)])
        row=dict(dataset='medqa',n=2,source_id='A',**dict.fromkeys(follow.REFERENCES,metric))
        data={'rows':[row,dict(row,dataset='aime2026')]}
        s=dict(sizes=[2],sources={'medqa':[dict(id='A')]},reference_results=e.digest(data))
        self.assertEqual(set(follow.reference_rows(e,s,data)),{('medqa',2,'A')})
        data['rows'].append(row)
        s['reference_results']=e.digest(data)
        with self.assertRaises(e.Invalid):
            follow.reference_rows(e,s,data)
        data['rows']=[row]
        metric['robust']=None
        s['reference_results']=e.digest(data)
        with self.assertRaises(e.Invalid):
            follow.reference_rows(e,s,data)


class RetryControls(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(e, 'OUT', root/'campaign'))
        self.folder = e.OUT/f'repair-retry-{retry.ARRAY}'
        self.repair = e.OUT/'repair'
        registry = root/'registry'
        e.atomic_json(registry/'registry.json', {})
        self.enterContext(patch.object(e.p.history, 'registry_root', return_value=registry))
        self.guard = self.enterContext(patch.object(e.p.history, 'guard'))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop('SLURM_JOB_ID', None)
        self.scope = dict(protocol=follow.NAME, parallelism=3)
        sizes = [2, 2, 4, 4, 4] + [3]*90 + [4]*66
        self.schedule = dict(phase='repair', scope=retry.SCOPE,
                             shards=[['math500', n, [j]] for j,n in enumerate(sizes)])
        rows = []
        for j in range(len(sizes)):
            if j < 5:
                e.atomic_json(self.repair/f'complete-{j}.json', retry.SCOPE)
                status = 'COMPLETED|0:0|' + ('HPCAIq|node14' if j < 3 else 'NA100q|node01')
            else:
                (self.repair/f'slurm-{retry.ARRAY}_{j}.log').write_text(retry.PROBE+'\n'+retry.ERROR+'\n')
                status = 'FAILED|1:0|NA100q|node01'
            rows.append(f'{retry.ARRAY}_{j}|{status}')
        self.accounting = '\n'.join(rows)
        def scheduler(argv):
            if argv[0] == 'sacct':
                return self.accounting
            self.assertEqual(argv[0], 'sbatch')
            return '888'
        self.schedule_call = self.enterContext(patch.object(e.p.history, 'command', side_effect=scheduler))

    def test_changed_source_schedule_is_rejected(self):
        original_scope = dict(implementation=follow.implementation(e), parent_runtime=e.code(follow.RUNTIME))
        key = e.digest(original_scope)
        campaign = e.OUT.parent/follow.NAME
        archive = campaign/'repair'
        schedule = dict(self.schedule, scope=key)
        e.atomic_json(campaign/'scope.json', original_scope)
        e.atomic_json(archive/'schedule.json', schedule)
        e.atomic_json(archive/'submission.json', dict(job=retry.ARRAY, scope=e.digest(schedule)))
        with patch.object(e.old, 'OUT', campaign.parent/'parent'), patch.object(e, 'ARMS'), \
             patch.object(retry, 'SCOPE', key):
            self.assertEqual(retry.load_run(e), (original_scope, schedule))
            e.atomic_json(archive/'schedule.json', dict(schedule, shards=schedule['shards'][1:]))
            with self.assertRaisesRegex(e.Invalid, 'schedule'):
                retry.load_run(e)

    def test_retry_only_before_work_started(self):
        partial = self.repair/'math500-3'/f'{follow.ARM}-5'
        partial.mkdir(parents=True)
        (self.repair/f'slurm-{retry.ARRAY}_6.log').write_text('failure after repair\n'+retry.ERROR)
        self.assertEqual(retry.candidates(e, self.schedule), list(range(7,161)))
        self.accounting = self.accounting.replace('HPCAIq|node14', 'NA100q|node01')
        with self.assertRaisesRegex(e.Invalid, 'target node'):
            retry.candidates(e, self.schedule)
        self.accounting = self.accounting.split('\n',1)[1]
        with self.assertRaisesRegex(e.Invalid, 'accounting'):
            retry.candidates(e, self.schedule)

    def test_submission_reconciliation_and_original_index(self):
        def submit():
            retry.submit(e, self.scope, self.schedule, self.folder)
        submit()
        metadata = e.p.load(self.folder/'binding.json')
        key = e.digest(metadata)
        self.assertEqual(metadata['indices'], list(range(5,161)))
        self.assertEqual(metadata['owner_losses'], 534)
        self.guard.assert_called_once()
        self.assertEqual(self.guard.call_args.kwargs, dict(allow_accounted_overlap=True, requested_gpus=3))
        calls = [c.args[0] for c in self.schedule_call.call_args_list if c.args[0][0] == 'sbatch']
        self.assertEqual(len(calls), 2)
        for call in calls:
            for arg in ('--array=0-155%3', '--partition=HPCAIq', '--nodelist=node14', '--gres=gpu:1'):
                self.assertIn(arg, call)
        count = self.schedule_call.call_count
        submit()
        # Simulate a driver exit between the durable registry and local receipt writes.
        (self.folder/'submission.json').unlink()
        submit()
        self.assertEqual(self.schedule_call.call_count, count)
        self.assertEqual(e.p.load(self.folder/'submission.json'), dict(scope=key, job='888'))
        torch = Mock()
        torch.cuda.device_count.return_value = 1
        torch.cuda.get_device_properties.return_value.total_memory = 80000000000
        env = dict(SLURM_JOB_ID='889', CUDA_VISIBLE_DEVICES='0', SLURM_ARRAY_JOB_ID='888',
                   SLURM_ARRAY_TASK_ID='1', SLURM_JOB_NODELIST='node14')
        with patch.dict(os.environ, env), patch.dict(sys.modules, torch=torch), patch.object(sys,'path',sys.path[:]), \
             patch.object(e, 'repairs') as run, patch.object(follow, 'model_inventory', return_value='pinned'):
            retry.allocated(e, self.scope, self.schedule, self.folder, key)
            run.assert_called_once_with(self.scope, 'pinned', 'math500', 3, [6])
            self.assertEqual(e.p.load(self.repair/'complete-6.json'), retry.SCOPE)
            self.assertFalse((self.repair/'complete-5.json').exists())
            with self.assertRaisesRegex(e.Invalid, 'already exists'):
                retry.allocated(e, self.scope, self.schedule, self.folder, key)
            os.environ['SLURM_JOB_NODELIST'] = 'node01'
            with self.assertRaisesRegex(e.Invalid, 'placement'):
                retry.allocated(e, self.scope, self.schedule, self.folder, key)
            run.assert_called_once()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime',type=Path,default=follow.RUNTIME)
    args=parser.parse_args()
    follow.RUNTIME=args.runtime.resolve()
    e,report=follow.runtime()
    unittest.main(argv=[sys.argv[0]],verbosity=2)
