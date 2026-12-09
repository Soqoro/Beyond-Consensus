"""Offline Gemini campaign controls. Uses the same archived worker runtime as production."""
import argparse
from contextlib import contextmanager
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import gemini as g
import gemini_api as api


def fixture_plan(n=2):
    return {'tasks':[dict(owner=i%n, responsibility='Derive a result', parents=[i-1] if i else []) for i in range(n+2)]}


def response(plan):
    return dict(raw=e.json.dumps(plan),boundary_valid=True,outcome='response',model_version='fixture',
                input_tokens=100,output_tokens=30)


class Controls(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.enterContext(patch.object(e,'OUT',self.out))
        self.enterContext(patch.object(e,'ARMS',(g.ARM,)))
        self.enterContext(patch.object(e,'SIZES',(2,)))
        self.enterContext(patch.object(api,'key',return_value='fixture'))
        self.source = dict(id='x',problem='Fixture')
        self.meta = {'name':'models/'+api.MODEL, 'version':'fixture', 'outputTokenLimit':4096}
        self.enterContext(patch.object(api,'metadata',return_value=self.meta))
        self.s = dict(sources={'math500':[self.source]},sizes=[2],planner_calls=1,metadata=self.meta)
        self.s['requests'] = {'math500/2/0':e.digest(g.payload(e,self.s,'math500',2,0))}
        self.folder = e.work('math500',2,0,g.ARM)

    def test_public_prompt_and_schema(self):
        req = e.old.experiment.request('math500',self.source,2)
        body = g.payload(e,self.s,'math500',2,0)
        self.assertEqual(body['contents'],[dict(role='user',parts=[dict(text=e.json.dumps(req,ensure_ascii=False,sort_keys=True,separators=(',',':')))])])
        self.assertEqual(body['generationConfig']['responseJsonSchema']['properties']['tasks']['minItems'],4)
        self.assertEqual(body['generationConfig']['maxOutputTokens'],e.p.OUTPUT)
        with self.assertRaises(e.Invalid):
            e.old.experiment.request('math500',dict(self.source,answer='gold'),2)

    def test_provider_metadata_and_metering(self):
        with patch.object(api,'exchange',return_value={'name':'models/different','supportedGenerationMethods':['generateContent']}):
            # setUp replaces metadata, so exercise the actual checker via saved function.
            with self.assertRaises(ValueError):
                original_metadata()
        data = dict(modelVersion='model-fixture',usageMetadata=dict(promptTokenCount=100,totalTokenCount=150,thoughtsTokenCount=20),
                    candidates=[dict(finishReason='STOP',content={'parts':[{'thought':True,'text':'hidden'},{'text':'{}'}]})])
        obs = api.extract(data)
        self.assertEqual((obs['raw'],obs['input_tokens'],obs['output_tokens'],obs['boundary_valid']),('{}',100,50,True))
        data['candidates'][0]['finishReason']='MAX_TOKENS'
        self.assertFalse(api.extract(data)['boundary_valid'])
        self.assertNotIn('output_tokens',api.extract({'promptFeedback':{'blockReason':'SAFETY'}}))
        with patch.object(api,'exchange',side_effect=TimeoutError):
            self.assertEqual(api.generate({},'fixture')['outcome'],'delivery_unknown')

    def test_eight_hundred_five_bound_public_requests(self):
        self.enterContext(patch.object(e,'SIZES',range(2,9)))
        sources = {ds:[({'id':f'i{i}','question':'Fixture','options':dict(zip('ABCD','wxyz'))}
                        if ds=='medqa' else {'id':f'i{i}','problem':'Fixture'}) for i in range(count)]
                   for ds,count in g.original.COUNTS.items()}
        parent = dict(sources=sources,sizes=list(range(2,9)),evaluators={},parent_runtime='fixture',model='fixture',
                      worker_revision=e.p.REV27,clean_worker_call_cap=5635)
        rows = [dict(dataset=ds,source_id=x['id'],n=n,**{a:dict(correct=False,robust=False) for a in g.CONTROLS})
                for ds,rr in sources.items() for x in rr for n in parent['sizes']]
        s = g.build_scope(e,parent,dict(rows=rows),{},self.meta)
        self.assertEqual((len(s['requests']),len(e.cells(s)),s['clean_worker_call_cap'],s['parallelism']),(805,161,5635,3))
        self.assertEqual(s['partitions'],'HPCAIq')
        with self.assertRaises(e.Invalid):
            g.build_scope(e,parent,dict(rows=rows[:-1]),{},self.meta)

    def test_clean_and_replay_seal(self):
        with patch.object(api,'generate',return_value=response(fixture_plan())) as send:
            g.hosted_plans(e,self.s)
            g.hosted_plans(e,self.s)
            send.assert_called_once()
        @contextmanager
        def model_at(model,idx):
            self.assertEqual(idx,1)
            yield 'worker','tok'
        journal=Mock()
        journal.snapshot.return_value={'totals':{'actual_tokens':21}}
        with patch.object(e.p,'model_at',model_at), patch.object(e,'transport',return_value='tr'), \
             patch.object(e.p,'SlotJournal',return_value=journal) as build, \
             patch.object(e.old.experiment,'execute',return_value={'status':'completed','terminal':'fixture'}) as execute:
            g.clean(e,self.s,{},'math500',2,[0])
            execute.assert_called_once_with(journal,'math500',self.source,2,fixture_plan())
            binding=e.digest([e.digest(self.s),'math500',2,self.folder.name,fixture_plan()])
            build.assert_called_once_with(self.folder,'tr',binding,4)
            self.assertEqual(e.p.load(self.folder/'execution.json')['usage']['actual_tokens'],21)
            path=self.folder/'proposal/result.json'
            e.atomic_json(path,dict(e.p.load(path),raw='{}'))
            with self.assertRaises(e.Invalid):
                g.clean(e,self.s,{},'math500',2,[0])

    def test_api_failure_distinct_from_invalid_plan_and_no_resend(self):
        err=dict(outcome='http_error',http_status=429,boundary_valid=False,raw='')
        with patch.object(api,'generate',return_value=err) as send:
            with self.assertRaisesRegex(RuntimeError,'429'):
                g.hosted_plans(e,self.s)
            g.hosted_plans(e,self.s)
            send.assert_called_once()
        with patch.object(e.p,'model_at') as load:
            g.clean(e,self.s,{},'math500',2,[0])
            load.assert_not_called()
        self.assertEqual(e.p.load(self.folder/'execution.json')['status'],'provider_error')

    def test_lost_response_is_not_resent(self):
        with patch.object(api,'generate',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                g.hosted_plans(e,self.s)
        with patch.object(api,'generate') as send:
            g.hosted_plans(e,self.s)
            send.assert_not_called()
        self.assertEqual(e.p.load(self.folder/'proposal/result.json')['outcome'],'delivery_unknown')

    def test_invalid_dag_excluded_before_worker(self):
        plan=fixture_plan()
        plan['tasks'][0]['parents']=[3]
        with patch.object(api,'generate',return_value=response(plan)):
            g.hosted_plans(e,self.s)
        with patch.object(e.p,'model_at') as load:
            g.clean(e,self.s,{},'math500',2,[0])
            load.assert_not_called()
        self.assertEqual(e.p.load(self.folder/'execution.json')['status'],'invalid_plan')

    def test_phase_wait_and_registration(self):
        with patch.object(api,'generate',return_value=response(fixture_plan())):
            g.hosted_plans(e,self.s)
        schedule={'scope':e.digest(self.s),'phase':'clean','shards':[['math500',2,[0]]]}
        e.atomic_json(self.out/'clean/schedule.json',schedule)
        e.atomic_json(self.out/'clean/submission.json',{'scope':e.digest(schedule),'job':'111'})
        e.atomic_json(self.out/'clean/complete-0.json',e.digest(self.s))
        with patch.dict(g.os.environ,{'GEMINI_API_KEY':'fixture'}), patch.object(e,'submit') as register:
            prepared=dict(self.s,partitions='HPCAIq')
            e.atomic_json(self.out/'proposals.json',dict(scope=e.digest(prepared),receipts=self.s['requests']))
            g.submit(e,prepared,'clean')
            register.assert_called_once_with(prepared,'clean',entry=Path(g.__file__).resolve(),partitions='HPCAIq')
            self.assertNotIn('GEMINI_API_KEY',g.os.environ)
        with patch.object(e.p.history,'command',side_effect=['111','']), patch('beyond_consensus.experiments.cluster.terminal_accounting',return_value=True), \
             patch.object(g.time,'sleep') as pause:
            g.wait_phase(e,self.s,'clean')
            pause.assert_called_once()

    def test_clean_to_all_owner_repair_and_graded_cost(self):
        path=self.out/'fixture.jsonl'
        path.write_text(e.json.dumps(dict(unique_id='x',answer='1'))+'\n')
        self.s['evaluators']={'math500':{'path':str(path),'sha256':e.file_hash(path)}}
        with patch.object(api,'generate',return_value=response(fixture_plan())):
            g.hosted_plans(e,self.s)

        class Worker:
            binding={'inventory_digest':'fixture'}
            def render(self,req):
                return dict(input_tokens=2,fields=req['payload']['required_string_fields'])
            def generate(self,rendered):
                return dict(final_text=e.json.dumps(dict.fromkeys(rendered['fields'],'1')),
                            finish_reason='eos',input_tokens=2,output_tokens=1)
        @contextmanager
        def load(model,idx):
            self.assertEqual(idx,1)
            yield 'worker','tok'
        model={'inventory27':'fixture'}
        with patch.object(e.p,'model_at',load), patch.object(e,'transport',return_value=Worker()):
            g.clean(e,self.s,model,'math500',2,[0])
            self.assertEqual(e.schedules(self.s,'repair'),[('math500',2,[0])])
            e.repairs(self.s,model,'math500',2,[0])
        for phase in ('clean','repair'):
            e.atomic_json(self.out/phase/'complete-0.json',e.digest(self.s))
        ref=dict(status='completed',correct=True,robust=True,mean=20,owners=[dict(tokens=16),dict(tokens=24)],
                 planner_tokens=40,clean_tokens=40)
        history={'rows':[dict(dataset='math500',n=2,source_id='x',**{a:ref for a in g.CONTROLS})]}
        g.write_report(e,report,self.s,history,{})
        out=e.p.load(self.out/'results.json')
        self.assertTrue(out['final'])
        self.assertEqual(out['coverage']['owner_receipts'],2)
        own=out['rows'][0][g.ARM]
        self.assertEqual([o['tokens'] for o in own['owners']],[12,9])
        cohort=out['summary']['all/all']['all_four']
        self.assertEqual((cohort['cases'],cohort['mean_tokens'][g.ARM],cohort['mean_worst_owner_tokens'][g.ARM]),(1,10.5,12))

    def test_report_preserves_unmetered_attempt_and_empty_intersection(self):
        path=self.out/'fixture-grade.jsonl'
        path.write_text(e.json.dumps(dict(unique_id='x',answer='1'))+'\n')
        self.s['evaluators']={'math500':{'path':str(path),'sha256':e.file_hash(path)}}
        with patch.object(api,'generate',return_value=dict(outcome='http_error',http_status=403,raw='',boundary_valid=False)):
            with self.assertRaises(RuntimeError):
                g.hosted_plans(e,self.s)
            g.hosted_plans(e,self.s)
        g.clean(e,self.s,{},'math500',2,[0])
        e.atomic_json(self.out/'clean/complete-0.json',e.digest(self.s))
        ref=dict(status='invalid_plan',correct=False,robust=False,owners=[],planner_tokens=0,clean_tokens=0)
        history={'rows':[dict(dataset='math500',n=2,source_id='x',**{a:ref for a in g.CONTROLS})]}
        g.write_report(e,report,self.s,history,{})
        out=e.p.load(self.out/'results.json')
        self.assertTrue(out['final'])
        self.assertEqual(out['coverage']['owner_receipts'],0)
        pair=out['summary']['all/all'][g.ARM+'__vs__'+g.CONTROLS[0]]
        self.assertEqual((pair['arms'][g.ARM]['valid'],pair['cases'],pair['arms'][g.ARM]['unmetered_attempts']), (0,0,1))
        self.assertIsNone(pair['arms'][g.ARM]['planner_tokens'])
        self.assertIsNone(pair['mean_worst_owner_tokens'][g.ARM])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime',type=Path,default=g.original.RUNTIME)
    args=parser.parse_args()
    g.original.RUNTIME=args.runtime.resolve()
    original_metadata=api.metadata
    e,report=g.original.runtime()
    unittest.main(argv=[sys.argv[0]],verbosity=2)
