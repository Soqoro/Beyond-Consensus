"""Offline OpenAI transport, hosted-only launch and frozen worker handoff checks."""
import argparse
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from openai_expanded import PLANNER, hosted, openai_api as api


def provider_reply(parts, *, status='completed'):
    return dict(id='fixture', model=api.MODEL, status=status,
                output=[dict(type='reasoning', summary=[]),
                        dict(type='message', role='assistant', status=status, content=parts)],
                usage=dict(input_tokens=60, output_tokens=40, total_tokens=100,
                           output_tokens_details=dict(reasoning_tokens=15)))


class Controls(unittest.TestCase):
    def test_request_matches_frozen_public_text(self):
        src = dict(id='q', problem='Fixture')
        request = e.old.experiment.request('math500', src, 4)
        body = api.body(request, e.p.OUTPUT)
        self.assertEqual(body['input'], hosted.api.body(request, e.p.OUTPUT)['contents'][0]['parts'][0]['text'])
        self.assertEqual(body['text']['format']['schema'], hosted.api.body(request, e.p.OUTPUT)['generationConfig']['responseJsonSchema'])
        self.assertTrue(body['text']['format']['strict'])
        self.assertEqual((body['model'], body['store'], body['max_output_tokens']), ('gpt-6-luna', False, 4096))
        with self.assertRaises(e.Invalid):
            e.old.experiment.request('math500', dict(src, reference_answer='private'), 4)

    def test_access_and_auth(self):
        obj = dict(id=api.MODEL, object='model', created=1, owned_by='fixture')
        with patch.dict(os.environ, OPENAI_API_KEY='fixture'), patch.object(api, 'exchange_json', return_value=obj) as exchange:
            self.assertEqual(obj, api.metadata())
            exchange.assert_called_once_with(api.MODEL_URL, {'Authorization': 'Bearer fixture'})
            exchange.return_value = dict(obj, id='other')
            with self.assertRaises(ValueError):
                api.metadata()
        with patch.object(api, 'exchange_json', side_effect=TimeoutError) as exchange:
            row = api.generate({'input':'fixture'}, 'fixture')
            exchange.assert_called_once_with(api.URL, {'Authorization':'Bearer fixture'}, {'input':'fixture'})
            self.assertEqual(row['outcome'], 'delivery_unknown')
            self.assertNotIn('output_tokens', row)

    def test_refusal_incomplete_failed_and_usage(self):
        parts = [dict(type='output_text', text='{}')]
        data = provider_reply(parts)
        row = api.extract(data)
        self.assertEqual((row['boundary_valid'], row['input_tokens'], row['output_tokens']), (True,60,40))
        self.assertEqual(row['usage']['output_tokens_details']['reasoning_tokens'],15)
        refused = api.extract(provider_reply([dict(type='refusal', refusal='fixture')]))
        self.assertFalse(refused['boundary_valid'])
        self.assertEqual(refused['finish'], 'refusal')
        incomplete = api.extract(dict(provider_reply(parts,status='incomplete'), incomplete_details={'reason':'max_output_tokens'}))
        self.assertEqual((incomplete['boundary_valid'], incomplete['finish']), (False,'max_output_tokens'))
        self.assertEqual(api.extract(dict(data,status='failed'))['outcome'], 'provider_failure')
        self.assertFalse(api.extract(dict(data,output=data['output']+[data['output'][-1]]))['boundary_valid'])
        self.assertNotIn('output_tokens', api.extract(dict(data, usage=None)))

    def test_plan_only_805_resume_and_worker_registration(self):
        original = hosted.original
        sources = {ds:[({'id':f'q{i}', 'question':'Public fixture', 'options':dict(zip('ABCD','wxyz'))}
                        if ds=='medqa' else {'id':f'q{i}', 'problem':'Public fixture'}) for i in range(count)]
                   for ds,count in original.COUNTS.items()}
        parent = dict(sources=sources, sizes=list(original.SIZES), evaluators={}, parent_runtime=e.code(original.RUNTIME),
                      model='frozen worker fixture', worker_revision=e.p.REV27, clean_worker_call_cap=5635)
        controls = {a:dict(robust=True, correct=True) for a in hosted.CONTROLS}
        history = {'rows':[dict(dataset=ds,n=n,source_id=src['id'],**controls) for ds,rr in sources.items()
                           for src in rr for n in original.SIZES]}
        sends = []
        def exchange(url, headers, body=None):
            if url == api.MODEL_URL and body is None:
                return dict(id=api.MODEL,object='model',created=1,owned_by='fixture')
            self.assertEqual(url,api.URL)
            data=json.loads(body['input'])
            sends.append((data['source']['id'],data['agents'],data['answer_field']))
            if len(sends)==1:
                return provider_reply([dict(type='refusal',refusal='fixture')])
            n=data['agents']
            plan={'tasks':[{'owner':i%n, 'responsibility':'Fixture task', 'parents':[i-1] if i else []}
                           for i in range(n+2)]}
            return provider_reply([dict(type='output_text', text=json.dumps(plan))])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, OPENAI_API_KEY='fixture'), \
             patch.object(e.old,'OUT',Path(tmp)/'frozen-source'), patch.object(e,'OUT'), patch.object(e,'ARMS'), \
             patch.object(original,'runtime',return_value=(e,report)), patch.object(hosted,'inputs',return_value=(parent,history,{})), \
             patch.object(original,'model_inventory'), patch.object(api,'exchange_json',side_effect=exchange), \
             patch.object(e,'submit') as submit, patch.object(e,'allocated') as allocated, redirect_stdout(io.StringIO()) as output:
            for action in ('prepare','plan','plan'):
                with patch.object(sys,'argv',['openai_expanded.py',action]):
                    hosted.main(PLANNER)
            self.assertEqual(len(sends),805)
            self.assertEqual(e.OUT,Path(tmp)/PLANNER.name)
            self.assertFalse((Path(tmp)/hosted.GEMINI.name).exists())
            self.assertFalse((e.OUT/'clean'/'submission.json').exists())
            self.assertFalse(list(e.OUT.rglob('execution.json')))
            self.assertEqual(json.loads(output.getvalue().splitlines()[-1])['proposals'],dict(invalid_plan=1,valid_plan=804))
            submit.assert_not_called()
            allocated.assert_not_called()
            s=e.p.load(e.OUT/'scope.json')
            self.assertEqual((s['planner'],s['clean_worker_call_cap'],len(e.cells(s)),s['parallelism']), (api.MODEL,5635,161,3))
            seal=e.p.load(e.OUT/'proposals.json')
            self.assertEqual(seal['scope'],e.digest(s))
            self.assertEqual(len(seal['receipts']),805)
            ds,n,i,_=next(hosted.cases(e,s))
            hosted.clean(e,s,{},ds,n,[i],PLANNER.arm)
            self.assertEqual(e.p.load(e.work(ds,n,i,PLANNER.arm)/'execution.json')['status'],'invalid_plan')
            with patch.object(sys,'argv',['openai_expanded.py','submit','clean']):
                hosted.main(PLANNER)
            submit.assert_called_once_with(s,'clean',entry=PLANNER.entry,partitions='HPCAIq')
            self.assertNotIn('OPENAI_API_KEY',os.environ)


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--runtime',type=Path,default=hosted.original.RUNTIME)
    args=cli.parse_args()
    hosted.original.RUNTIME=args.runtime.resolve()
    e,report=hosted.original.runtime()
    unittest.main(argv=[sys.argv[0]],verbosity=2)
