"""Stage the Git-tracked expansion launcher alongside the frozen pilot runtime."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import tarfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from package import ROOT, build


def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args], text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--runtime', type=Path, default=Path.home()/'step640-27b-owner-loss.tar.gz')
    args = parser.parse_args()
    os.umask(0o077)
    if git('status', '--porcelain', '--untracked-files=all', '--', str(HERE.relative_to(ROOT)), 'configs/phase2'):
        parser.error('Use a clean checkout of the launcher and configs/phase2')
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        tmp = Path(tmp)
        bundle = tmp/'launcher.tar.gz'
        build(bundle, args.runtime)
        runtime = tmp/'runtime'
        with tarfile.open(bundle) as archive:
            archive.extractall(runtime, filter='data')
        files = {str(f.relative_to(runtime)): hashlib.sha256(f.read_bytes()).hexdigest()
                 for f in sorted(runtime.rglob('*')) if f.is_file()}
        provenance = {'commit': git('rev-parse', 'HEAD'), 'files': files,
                      'runtime_sha256': hashlib.sha256(args.runtime.read_bytes()).hexdigest()}
        marker = 'git-release.json'
        (runtime/marker).write_text(json.dumps(provenance, indent=2)+'\n')
        if output.exists():
            expected = json.loads((output/marker).read_text())
            actual = {str(f.relative_to(output)): hashlib.sha256(f.read_bytes()).hexdigest()
                      for f in output.rglob('*') if f.is_file() and f != output/marker}
            if expected != provenance or actual != files:
                parser.error('Existing launcher differs from this release; choose a fresh directory')
        else:
            runtime.rename(output)
    print(f"Release {provenance['commit']} staged in {output}")


if __name__ == '__main__':
    main()
