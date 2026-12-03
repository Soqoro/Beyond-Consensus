"""Build the browser-terminal archive from the byte-bound pilot runtime."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import tarfile

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]


def build(path, base=None):
    if base is None:
        base=ROOT/'outputs/step640-27b-owner-loss.tar.gz'
    if hashlib.sha256(base.read_bytes()).hexdigest()!='f0b638d1ccc1c41ef4be777f4ef7768bd41db7769195ac57d241b2b35859ec4b':
        raise ValueError('historical runtime archive changed')
    configs=ROOT/'configs/phase2'
    historical={r['source_id'] for r in json.loads((configs/'prospective_exposure_v1.json').read_bytes())['records']}
    for f in configs.glob('prospective_*_source_review_v1.json'):
        for b in json.loads(f.read_bytes())['cohort']['blocks']:
            historical.update(r['source_id'] for r in b['records'])
    with tarfile.open(path,'w:gz') as out, tarfile.open(base) as src:
        for m in src:
            if m.isfile() and (m.name.endswith('.py') or m.name=='historical-math.json'):
                out.addfile(m,src.extractfile(m))
        for name in ('expanded.py','expanded_report.py','diamond_intake.py','check.py'):
            out.add(HERE/name,arcname=name)
        data=json.dumps(sorted(historical)).encode()
        member=tarfile.TarInfo('historical-exclusions.json')
        member.size=len(data)
        out.addfile(member,io.BytesIO(data))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    build(parser.parse_args().output)
