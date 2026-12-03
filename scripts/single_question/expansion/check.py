"""Synthetic CPU-only end-to-end controls for the distributed expansion package."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import expanded as e
import expanded_report as report


class Controls(unittest.TestCase):
    def test_runtime(self):
        self.assertEqual(e.old.code_hash(),'6e8948008a766b8476c5a7e81b3f8c959bcb0680869296d488969241b39b3556')
        s={'sources':{ds:[None]*v for ds,v in e.TARGET.items()}}
        cells=e.cells(s)
        self.assertEqual(len(cells),182)
        self.assertEqual(sum(len(ii)*2*(n+2) for _,n,ii in cells),12740)

    def test_selection(self):
        rows=[dict(id=str(i),problem='Q'+str(i)) for i in range(12)]
        rows += [dict(id='dup',problem='Q0'),dict(id='pic',problem='In the diagram shown below')]
        def pick(rr):
            return [r['id'] for r in e.select('math500',rr,{'1'},{str(i):(i%2,) for i in range(12)},set(),8)]
        ids=pick(rows)
        self.assertEqual(ids,pick(list(reversed(rows))))
        self.assertFalse({'dup','0','1','pic'}.intersection(ids))
        self.assertEqual(sum(int(k)%2 for k in ids),4)

    def test_missing_arm_and_pending(self):
        a,b=e.ARMS
        row=dict(status='completed',correct=True,robust=True,mean=5,owners=[],planner_tokens=1,clean_tokens=9)
        pending=dict(row,status='pending',correct=None,robust=None,mean=None)
        t=report.stats([{a:row,b:pending}])
        self.assertEqual(t['arms'][a]['robust_accuracy'],1)
        self.assertIsNone(t['arms'][b]['robust_accuracy'])
        self.assertIsNone(t['saving_pct'])

    def test_replay_and_loss(self):
        n=2
        src=dict(id='unit-test',problem='Synthetic question')
        plan={'tasks':[dict(owner=i%2,parents=[i-1] if i else [],responsibility='Synthetic step') for i in range(4)]}
        scope=dict(sources={'math500':[src]})
        with tempfile.TemporaryDirectory() as tmp, patch.object(e,'OUT',Path(tmp)):
            folder=e.work('math500',n,0,e.ARMS[0])
            folder.mkdir(parents=True)
            e.atomic_json(folder/'proposal/result.json',dict(boundary_valid=True,raw=json.dumps(plan)))
            e.atomic_json(folder/'plan.json',plan)
            org=e.digest([e.digest(scope),'math500',n,folder.name,plan])
            by_slot={}
            class Journal:
                def invoke(self,req,slot,event):
                    text=json.dumps({name:'1' for name in req['payload']['required_string_fields']})
                    obs=dict(finish_reason='eos',input_tokens=2,output_tokens=1,final_text=text)
                    row=dict(id=event,event=event,slot=slot,state='completed',actual_tokens=3,input_tokens=2,
                             observation=obs,request=req,reservation_tokens=2+e.p.history.screen.OUTPUT)
                    by_slot.setdefault(slot,[]).append(row)
                    return row
            r=e.old.experiment.execute(Journal(),'math500',src,n,plan)
            for slot,attempts in by_slot.items():
                binding=dict(scope=org,transport=dict(inventory_digest='fixture'))
                state=dict(binding=binding,binding_digest=e.digest(binding),attempts=attempts)
                e.atomic_json(folder/f'journal-{slot}/ledger.json',dict(state=state,sha256=e.digest(state)))
            e.atomic_json(folder/'execution.json',dict(r,usage=dict(actual_tokens=12)))
            engine,ex,snap=e.restore(scope,dict(inventory27='fixture'),'math500',2,0,e.ARMS[0],Path(tmp))
            engine.journal=Journal()
            for owner,expected in enumerate((12,9)):
                repair=e.loss.recover(engine,ex,snap,f'o{owner}',f'loss-{owner}',None)
                self.assertTrue(repair['complete'])
                self.assertEqual(repair['full_cost'],expected)


if __name__=='__main__':
    unittest.main()
