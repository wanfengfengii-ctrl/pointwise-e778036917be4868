"""Real-HTTP demonstration of the dual-booklet protected press contract.

Runs the rerunnable first PROTECTED.md example (A,B,C,D positions;
K candidates A,B,C; U candidates A,B; ordinary V only D) through the loopback
fixture server: open/install, machine query, the robust C-first steps,
mid-run reconcile (202), terminal reconcile (200), scan acceptance, seal
and old-booklet archive lookup.  Exits non-zero if any result disagrees.
"""
import json
import tempfile

from protected_fixture import running, seed


def main():
    summary = {}
    with tempfile.TemporaryDirectory(prefix='protected-demo-') as directory:
        with running(directory) as (server, client):
            seed(client, 'ABCD', {'K': 'ABC', 'U': 'AB', 'V': 'D'})

            opened = client.call('/protected-runs', {
                'run': 'dual-day', 'shift': 'day', 'requests': ['D-K', 'D-U'],
            })
            summary['open'] = opened

            first = client.call('/protected-runs/dual-day/press')
            summary['first_next'] = first['next']
            assert first['next']['sheets'] == ['C'], first

            k_step = client.call('/protected-runs/dual-day/step', {'step': 1})
            summary['k_step'] = k_step
            assert (k_step['sheet'], k_step['quality']) == ('C', 'pass')

            mid = client.call('/protected-runs/dual-day/reconcile', {}, status=202)
            summary['mid_reconcile_status'] = mid['status']
            assert mid['status'] == 'ready'

            u_step = client.call('/protected-runs/dual-day/step', {'step': 2})
            summary['u_step'] = u_step
            assert (u_step['sheet'], u_step['quality']) == ('A', 'pass')

            machine_final = client.call('/protected-runs/dual-day/press')
            assert machine_final['status'] == 'complete' and machine_final['next'] is None

            reconciled = client.call('/protected-runs/dual-day/reconcile', {})
            summary['reconcile'] = {
                'status': reconciled['status'],
                'result': reconciled['result'],
                'receipts': reconciled['receipts'],
            }
            assert reconciled['result'] == 'complete' and len(reconciled['receipts']) == 2

            acceptances = []
            for receipt in reconciled['receipts']:
                accepted = client.call('/deliveries', {
                    'booklet': receipt['booklet'],
                    'sheet': receipt['sheet'],
                    'operation': receipt['operation'],
                    'imprint_id': receipt['imprint_id'],
                })
                acceptances.append(accepted)
            summary['acceptances'] = acceptances
            assert all(item['status'] == 'accepted' for item in acceptances)

            sealed = client.call('/seals', {'shift': 'day', 'seal': 'dual-close'})
            summary['seal_booklets'] = [item['booklet'] for item in sealed['booklets']]
            assert summary['seal_booklets'] == ['K', 'U']

            archive_k = client.call('/archive/K')
            summary['archive_K'] = {'seal': archive_k['seal'], 'origin': archive_k['origin']}
            assert archive_k['origin']['sheet'] == 'C' and archive_k['seal'] == 'dual-close'

            takes = client.call('/machine/takes?batch=P')['takes']
            summary['machine_takes'] = takes
            assert [(t['booklet'], t['sheet']) for t in takes] == [('K', 'C'), ('U', 'A')]

    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    print('PROTECTED DEMO OK')


if __name__ == '__main__':
    main()
