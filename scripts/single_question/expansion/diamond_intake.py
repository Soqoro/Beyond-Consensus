"""Inspect an authorised local Diamond CSV. Keep all question content private."""
import argparse
import csv
import io
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from expanded import OUT, SEED, digest, file_hash, old, p, require


def inspect(receipt):
    record=p.load(receipt)
    require(record.get('read_authorized') is True and record.get('private_trace_storage_authorized') is True
            and record.get('authorization_reference','').strip(),'document release access and private trace permission')
    require(record['repository']=='Idavidrein/gpqa' and record['configuration']=='gpqa_diamond'
            and re.fullmatch('[0-9a-f]{40}',record['revision']),'official pinned Diamond release')
    path=Path(record['path'])
    require(path.name=='gpqa_diamond.csv' and path.stat().st_size<=32*1024*1024,'expected bounded Diamond CSV')
    raw=path.read_bytes()
    import hashlib
    require(hashlib.sha256(raw).hexdigest()==record['sha256'],'source receipt binding')
    provenance={k:record[k] for k in ('repository','configuration','revision')}
    ids=[]
    for row in csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))):
        public,private,_=old.adapters.gpqa(row,provenance)
        require(private['public_digest']==digest(public),'private source binding')
        ids.append(public['id'])
    require(len(ids)==len(set(ids)) and len(ids)>=56,'duplicate source identities or insufficient reserve')
    qualified=sorted(ids,key=lambda sid:digest([SEED,'qualification',sid]))[:6]
    dst=OUT/'diamond-qualification'
    dst.mkdir(exist_ok=True,parents=True)
    p.save_once(dst/'intake.json',dict(receipt=file_hash(receipt),provenance=provenance,
                reserved_qualification_ids=qualified,remaining_id_digest=digest(sorted(set(ids)-set(qualified))),
                status='pending_alias_review_and_live_qualification',primary_target=50))
    print(json.dumps(dict(inspected=len(ids),qualification_reserved=len(qualified),primary_target=50,
                          status='pending_alias_review_and_live_qualification')))


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('access_receipt',type=Path)
    inspect(parser.parse_args().access_receipt)
