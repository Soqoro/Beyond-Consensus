"""Original Qwen2.5-7B on the three retained expanded Experiment D benchmarks."""
import argparse
import json
import os
from pathlib import Path
from statistics import mean
import sys

HERE = Path(__file__).resolve().parent
RUNTIME = Path('/dataset/suaq0001/beyond-consensus/diagnostics/expanded-launcher-8a3502e')
PARENT = '7a3edf768f5e32dae19084cfe3aa88c4f8e66c35543aead54ae069485b3fbce8'
COUNTS = {'math500': 50, 'medqa': 50, 'aime2025': 15}
ARM = 'original_qwen7b'
REFERENCES = ('v2_step640', 'qwen35_27b')
SIZES = tuple(range(2, 9))
PARTITIONS = 'HPCAIq,NA100q,PA10080q,NH100q'
NAME = 'expanded-original-qwen7b-three-benchmarks-v2'


def runtime():
    # Transfer only the extension via Git. The pinned cluster package supplies model I/O.
    sys.path[:0] = [str(HERE), str(RUNTIME)]
    import expanded as e
    sys.path.insert(0, str(HERE))
    import expanded_report as report
    e.require(Path(e.__file__).resolve().parent == HERE and
              Path(report.__file__).resolve().parent == HERE and
              Path(e.p.__file__).resolve().parent == RUNTIME,
              'extension and frozen runtime locations')
    return e, report


def build_scope(e, parent, results, judgments):
    e.require(e.digest(parent) == PARENT and parent['implementation'] == e.code(RUNTIME),
              'expanded parent scope/runtime binding')
    e.require(results['scope'] == judgments['scope_digest'] == PARENT, 'reference data scope')
    e.require(judgments['reviewer'].strip() and judgments['kind'] in ('human', 'AI-assisted')
              and all(type(x) is bool for x in judgments['artifacts'].values()), 'parent blinded grades')
    for arm in REFERENCES:
        summary = results['summary']['all/all']['arms'][arm]
        e.require(summary['planned'] == summary['finished'] == 910 and
                  summary['all_owner_unknown'] == summary['unresolved_reservations'] == 0,
                  'final graded reference report required')
    sources = {ds: parent['sources'][ds] for ds in COUNTS}
    e.require({ds: len(rows) for ds, rows in sources.items()} == COUNTS and
              parent['sizes'] == list(SIZES), 'inherited cohort and team sizes')
    fit = {}
    for ds, rows in sources.items():
        e.require(len({r['id'] for r in rows}) == len(rows), 'duplicate source')
        for n in SIZES:
            for r in rows:
                key = f"0/{n}/{ds}/{r['id']}"
                fit[key] = parent['fit'][key]
    e.require(len(fit) == 805, 'original 7B prompt binding count')
    worker_calls = sum(len(rows)*(n+2) for rows in sources.values() for n in SIZES)
    return dict(protocol=NAME, parent=PARENT, parent_runtime=parent['implementation'],
                implementation=implementation(e), model=parent['model'], arms=[ARM], adapter=None,
                planner='Qwen/Qwen2.5-7B-Instruct', revision=e.p.REV7,
                worker='Qwen/Qwen3.5-27B', worker_revision=e.p.REV27,
                sources=sources, sizes=list(SIZES), fit=fit,
                evaluators={ds: parent['evaluators'][ds] for ds in sources},
                reference_results=e.digest(results), reference_judgments=e.digest(judgments),
                planner_calls=len(fit), clean_worker_call_cap=worker_calls, clean_token_cap=(len(fit)+worker_calls)*16384,
                partitions=PARTITIONS, parallelism=3, account_external_gpu_job=True)


def implementation(e):
    return e.digest({name: e.file_hash(HERE/name) for name in
                     ('original_qwen.py', 'expanded.py', 'expanded_report.py')})


def reference_files(e):
    parent = e.old.OUT.parent/'step640-27b-expanded-v1'
    return tuple(e.p.load(parent/name) for name in ('scope.json', 'results.json', 'math-judgments.json'))


def model_inventory(e, scope):
    model = e.p.load(e.p.ARCHIVE/'scope.json')
    e.require(e.digest(model) == scope['model'] == e.p.interface.PARENT_SCOPE,
              'frozen base and worker inventory')
    return model


def row_key(row):
    return row['dataset'], row['n'], row['source_id']


def reference_rows(e, scope, results):
    expected = {(ds, n, src['id']) for ds, sources in scope['sources'].items()
                for src in sources for n in scope['sizes']}
    rows = {}
    e.require(e.digest(results) == scope['reference_results'], 'reference results changed')
    for r in results['rows']:
        if r['dataset'] not in scope['sources']:
            continue
        key = row_key(r)
        e.require(key in expected and key not in rows, 'unmatched or duplicate historical row')
        for a in REFERENCES:
            x = r[a]
            e.require(type(x['robust']) is bool and type(x['correct']) is bool and
                      (x['status'] != 'completed' or (len(x['owners']) == r['n'] and
                       {o['owner'] for o in x['owners']} == set(range(r['n'])))),
                      'incomplete historical grades or owner receipts')
        rows[key] = {a: r[a] for a in REFERENCES}
    e.require(rows.keys() == expected, 'missing historical attempts')
    return rows


def clean_original(e, s, model, ds, n, indices):
    with e.p.model_at(model, 0, tuned=False) as (planner, tok):
        e.proposals(s, ds, n, indices, ARM, planner, tok)
        del planner, tok
    cases = [(i, e.work(ds, n, i, ARM)) for i in indices]
    plans = [(i, folder, e.p.load(folder/'plan.json')) for i, folder in cases if (folder/'plan.json').is_file()]
    if plans:
        with e.p.model_at(model, 1) as (worker, tok):
            transport = e.transport(tok, worker, ds, n, model)
            for i, folder, plan in plans:
                key = e.digest([e.digest(s), ds, n, folder.name, plan])
                journal = e.p.SlotJournal(folder, transport, key, n+2)
                result = e.old.experiment.execute(journal, ds, s['sources'][ds][i], n, plan)
                e.atomic_json(folder/'execution.json', dict(result, usage=journal.snapshot()['totals']))


def matched(rows, arms):
    pairs = [r for r in rows if all(r[a]['robust'] is True for a in arms)]
    costs = {a: mean(r[a]['mean'] for r in pairs) if pairs else None for a in arms}
    worst = {a: mean(max(o['tokens'] for o in r[a]['owners']) for r in pairs) if pairs else None
             for a in arms}
    return dict(cases=len(pairs), mean_tokens=costs, mean_worst_owner_tokens=worst)


def compare(e, report, scope, history, rows):
    expected = set(history)
    for r in rows:
        key = row_key(r)
        e.require(key in expected, 'duplicate or unmatched new attempt')
        expected.remove(key)
        r.update(history[key])
    e.require(not expected, 'new run missing cohort rows')
    tables = {}
    for ds in ('all', *scope['sources']):
        for n in ('all', *SIZES):
            subset = [r for r in rows if ds in ('all', r['dataset']) and n in ('all', r['n'])]
            table = {}
            for arms in ((ARM, REFERENCES[0]), (ARM, REFERENCES[1]), REFERENCES):
                summary = report.stats(subset, arms=arms)
                summary.update(matched(subset, arms))
                if summary['cases'] and all(r[a]['robust'] is not None for r in subset for a in arms):
                    summary['saving_interval'] = report.interval(subset, arms=arms)
                table['__vs__'.join(arms)] = summary
            table['all_three'] = matched(subset, (ARM, *REFERENCES))
            tables[f'{ds}/{n}'] = table
    return tables


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    cli = parser.add_subparsers(dest='action', required=True)
    cli.add_parser('prepare')
    cli.add_parser('report')
    for action in ('submit', 'allocated'):
        sub = cli.add_parser(action)
        sub.add_argument('phase', choices=('clean', 'repair'))
        if action == 'allocated':
            sub.add_argument('binding')
    args = parser.parse_args()
    e, report = runtime()
    # These module settings apply only inside this extension's process.
    e.OUT = e.old.OUT.parent/NAME
    e.ARMS = (ARM,)
    path = e.OUT/'scope.json'
    if args.action == 'prepare':
        parent, results, judgments = reference_files(e)
        s = build_scope(e, parent, results, judgments)
        model_inventory(e, s)
        history = reference_rows(e, s, results)
        print('Retained historical controls:', json.dumps(report.stats(list(history.values()), arms=REFERENCES)))
        e.OUT.mkdir(exist_ok=True)
        e.p.save_once(path, s)
        print(json.dumps(dict(scope=e.digest(s), sources=COUNTS, concurrent_gpus=s['parallelism'], planner_calls=s['planner_calls'],
                              clean_worker_call_cap=s['clean_worker_call_cap'], clean_shards=len(e.cells(s)))))
        return
    s = e.p.load(path)
    e.require(s['protocol'] == NAME and s['parent'] == PARENT and s['arms'] == [ARM] and
              s['adapter'] is None and s['implementation'] == implementation(e) and
              s['parent_runtime'] == e.code(RUNTIME), 'frozen extension and runtime binding')
    if args.action == 'submit':
        # Re-derive from the immutable inputs on the login node before registering work.
        parent, results, judgments = reference_files(e)
        e.require(s == build_scope(e, parent, results, judgments), 'prepared scope changed')
        e.submit(s, args.phase, entry=Path(__file__).resolve(), partitions=s['partitions'])
    elif args.action == 'allocated':
        def clean(scope, model, ds, n, indices):
            clean_original(e, scope, model, ds, n, indices)
        e.allocated(s, args.phase, args.binding, clean_fn=clean, model_loader=lambda: model_inventory(e, s))
    else:
        _, results, judgments = reference_files(e)
        e.require(e.digest(judgments) == s['reference_judgments'], 'historical judgments changed')
        history = reference_rows(e, s, results)
        rows, pending = report.collect_rows(s, arms=(ARM,), output=e.OUT, case_path=e.work,
                                            inherited=judgments['artifacts'])
        tables = compare(e, report, s, history, rows)
        scope_digest = e.digest(s)
        eligibility = [(r['dataset'], r['n'], r['source_id']) for r in rows if r[ARM]['status'] == 'completed']
        clean_shards = len(e.cells(s))
        clean_receipts = sum((e.OUT/'clean'/f'complete-{i}.json').is_file() and
                             e.p.load(e.OUT/'clean'/f'complete-{i}.json') == scope_digest for i in range(clean_shards))
        expected_incidents = sum(n for _, n, _ in eligibility)
        actual_incidents = sum(len(r[ARM]['owners']) for r in rows)
        repair_shards = len(eligibility)
        repair_receipts = sum((e.OUT/'repair'/f'complete-{i}.json').is_file() and
                              e.p.load(e.OUT/'repair'/f'complete-{i}.json') == scope_digest for i in range(repair_shards))
        coverage = dict(clean_receipts=clean_receipts, clean_shards=clean_shards,
                        repair_receipts=repair_receipts, repair_shards_from_completions_so_far=repair_shards,
                        owner_receipts=actual_incidents, expected_from_completions_so_far=expected_incidents,
                        pending_math=len(pending))
        final = (clean_receipts == clean_shards and repair_receipts == repair_shards and
                 actual_incidents == expected_incidents and not pending and
                 all(r[ARM]['robust'] is not None and r[ARM]['status'] != 'pending' and
                     r[ARM]['unresolved_reserved'] == 0 for r in rows))
        e.atomic_json(e.OUT/'results.json', dict(scope=scope_digest, final=final, coverage=coverage,
                                                 rows=rows, summary=tables))
        e.atomic_json(e.OUT/'math-review.private.json', dict(scope_digest=e.digest(s), records=list(pending.values())))
        print(e.OUT/'results.json')
        print(json.dumps(dict(final=final, **coverage)))
        print(json.dumps(tables['all/all'], indent=2))


if __name__ == '__main__':
    main()
