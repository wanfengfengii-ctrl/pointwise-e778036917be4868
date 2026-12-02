import json
import tempfile
import unittest
from contextlib import closing

from tests.support import HttpCase
from protected_fixture import running, seed, without_desk, set_simulated_quality
from workbench.storage import open_database


class TestProtectedRunsHttp(HttpCase):
    def _seed_ex1(self, *, extra_booklets=()):
        self.prepare(('A', 'B', 'C', 'D'), booklets=('K', 'U', 'V', *extra_booklets))
        self.dispatch('K', ['A', 'B', 'C'])
        self.dispatch('U', ['A', 'B'])
        self.dispatch('V', ['D'])

    def _open(self, run='R1', requests=('D-K', 'D-U'), status=200, shift='day'):
        return self.call('/protected-runs', {
            'run': run, 'shift': shift, 'requests': list(requests),
        }, status=status)

    def _press(self, run='R1'):
        return self.call(f'/protected-runs/{run}/press')

    def _step(self, step, sheet=None, run='R1', status=200):
        body = {'step': step}
        if sheet is not None:
            body['sheet'] = sheet
        return self.call(f'/protected-runs/{run}/step', body, status=status)

    def _reconcile(self, run='R1', status=200):
        return self.call(f'/protected-runs/{run}/reconcile', {}, status=status)

    def _deliver_receipt(self, receipt, status=200, booklet=None):
        return self.call('/deliveries', {
            'booklet': booklet or receipt['booklet'],
            'sheet': receipt['sheet'],
            'operation': receipt['operation'],
            'imprint_id': receipt['imprint_id'],
        }, status=status)

    def test_open_shape_and_first_open_only_c(self):
        self._seed_ex1()
        opened = self._open()
        self.assertEqual(opened, {
            'run': 'R1', 'shift': 'day', 'requests': ['D-K', 'D-U'],
            'status': 'ready', 'result': None, 'receipts': [],
        })
        view = self._press()
        self.assertEqual(view['status'], 'active')
        self.assertEqual(view['next'], {
            'step': 1, 'request': 'D-K', 'booklet': 'K', 'sheets': ['C'],
        })
        self.assertEqual(self.call('/protected-runs/R1'), opened)

    def test_no_arrangement_returns_409_and_originals_still_print(self):
        self.prepare(('A', 'B', 'C', 'D'), booklets=('K', 'U', 'V'))
        self.dispatch('K', ['A', 'B'])
        self.dispatch('U', ['A', 'B'])
        self.dispatch('V', ['D'])
        denied = self._open(status=409)
        self.assertEqual(denied['error'], 'protected_no_arrangement')
        # The failed open created no group and bound nothing; ordinary flow works.
        k = self.press('K')
        u = self.press('U')
        self.assertEqual((k['take']['sheet'], k['impression']['quality']), ('A', 'pass'))
        self.assertEqual((u['take']['sheet'], u['impression']['quality']), ('B', 'pass'))
        self.assertEqual([t['sheet'] for t in self.takes()], ['A', 'B'])

    def test_full_robust_path_reconcile_deliver_seal_archive(self):
        self._seed_ex1()
        self._open()
        r1 = self._step(1)
        self.assertEqual((r1['sheet'], r1['sequence'], r1['operation'], r1['imprint_id']),
                         ('C', 1, 'R1-S1', 'imprint/1'))
        self.assertEqual(self._press()['next']['sheets'], ['A', 'B'])
        r2 = self._step(2)
        self.assertEqual((r2['booklet'], r2['sheet'], r2['sequence']), ('U', 'A', 2))
        self.assertEqual(self._press()['status'], 'complete')
        rec = self._reconcile()
        self.assertEqual((rec['status'], rec['result']), ('reconciled', 'complete'))
        self.assertEqual([r['step'] for r in rec['receipts']], [1, 2])
        k_receipt = next(r for r in rec['receipts'] if r['booklet'] == 'K')
        u_receipt = next(r for r in rec['receipts'] if r['booklet'] == 'U')
        self.assertEqual(self._deliver_receipt(k_receipt)['status'], 'accepted')
        self.assertEqual(self._deliver_receipt(u_receipt)['status'], 'accepted')
        # Ordinary V takes D after reconciliation and shares the sequence flow.
        v = self.press('V')
        self.assertEqual((v['take']['sheet'], v['take']['sequence']), ('D', 3))
        self.assertEqual([(t['booklet'], t['sheet'], t['sequence']) for t in self.takes()],
                         [('K', 'C', 1), ('U', 'A', 2), ('V', 'D', 3)])
        sealed = self.seal()
        self.assertEqual({b['booklet']: b['origin']['sheet'] for b in sealed['booklets']},
                         {'K': 'C', 'U': 'A'})
        self.assertEqual(self.call('/archive/K')['origin']['operation'], 'R1-S1')
        self.restart()
        self.assertEqual(self.call('/archive/K')['origin']['sheet'], 'C')
        self.assertEqual(self._reconcile()['receipts'], rec['receipts'])

    def test_reconcile_202_before_terminal_and_scan_blocked_until_reconciled(self):
        self._seed_ex1()
        self._open()
        r1 = self._step(1)  # K prints C good; U not started
        mid = self._reconcile(status=202)
        self.assertEqual(mid, {'run': 'R1', 'shift': 'day', 'requests': ['D-K', 'D-U'],
                               'status': 'ready', 'result': None, 'receipts': []})
        refused = self._deliver_receipt(r1)
        self.assertEqual(refused['status'], 'refused')
        self.assertEqual(refused['reason'], 'protected_not_reconciled')
        r2 = self._step(2)
        rec = self._reconcile()
        self.assertEqual(rec['result'], 'complete')
        accepted = self._deliver_receipt(next(r for r in rec['receipts'] if r['booklet'] == 'K'))
        self.assertEqual(accepted['status'], 'accepted')
        # The earlier refusal is cleared by the successful scan.
        self.assertEqual(self.call('/deliveries/K')['status'], 'accepted')

    def test_first_bad_replenishes_current_booklet_and_second_bad_stops(self):
        self._seed_ex1()
        self._open()
        self._step(1)  # K C good
        # Make both U candidates bad after K consumed C.
        set_simulated_quality(self.server, 'P', 'A', passes=False)
        set_simulated_quality(self.server, 'P', 'B', passes=False)
        self.assertEqual(self._press()['next']['sheets'], ['A', 'B'])
        r2 = self._step(2)
        self.assertEqual((r2['booklet'], r2['sheet'], r2['quality']), ('U', 'A', 'fail'))
        self.assertEqual(self._press()['next']['sheets'], ['B'])
        r3 = self._step(3)
        self.assertEqual((r3['sheet'], r3['quality']), ('B', 'fail'))
        view = self._press()
        self.assertEqual((view['status'], view['next']), ('stopped', None))
        rec = self._reconcile()
        self.assertEqual((rec['result'], [r['quality'] for r in rec['receipts']]),
                         ('stopped', ['pass', 'fail', 'fail']))
        takes = self.takes()
        self.assertEqual([(t['booklet'], t['sheet'], t['sequence']) for t in takes],
                         [('K', 'C', 1), ('U', 'A', 2), ('U', 'B', 3)])
        self.assertEqual(self._deliver_receipt(rec['receipts'][0])['status'], 'accepted')
        self.assertEqual(self._deliver_receipt(r2)['reason'], 'failed_impression')
        self.assertEqual(self._deliver_receipt(r3)['reason'], 'failed_impression')
        sealed = self.seal()
        self.assertEqual([b['booklet'] for b in sealed['booklets']], ['K'])

    def test_conflict_and_error_matrix(self):
        self._seed_ex1()
        # Reference/format errors are answered before any group exists.
        self.assertEqual(self.call('/protected-runs', {'run': 'RX', 'shift': 'day'}, status=400)['error'],
                         'invalid_input')
        self.assertEqual(self._open(run='RX', requests=('D-K', 'D-NOPE'), status=404)['error'],
                         'unknown_request')
        self.assertEqual(self.call('/protected-runs/ghost', status=404)['error'], 'unknown_protected_run')
        self.assertEqual(self.call('/protected-runs/ghost/press', status=404)['error'], 'unknown_protected_run')
        self.assertEqual(self.call('/protected-runs/ghost/reconcile', {}, status=404)['error'],
                         'unknown_protected_run')
        self._open()
        # Ordering and open-sheet enforcement.
        self.assertEqual(self._step(2, status=409)['error'], 'protected_step_order')
        self.assertEqual(self._step(1, sheet='A', status=409)['error'], 'sheet_not_open')
        r1 = self._step(1)
        # Same step same params re-claims the original receipt.
        self.assertEqual(self._step(1), r1)
        # Same sheet explicitly as originally chosen is the same parameters.
        self.assertEqual(self._step(1, sheet='C', status=200)['sheet'], 'C')
        # A changed sheet on the successful step is a parameter conflict.
        self.assertEqual(self._step(1, sheet='A', status=409)['error'], 'protected_step_conflict')
        # Same run id with changed order conflicts; another run in batch conflicts.
        self.assertEqual(self._open(requests=('D-U', 'D-K'), status=409)['error'],
                         'protected_run_conflict')
        self.assertEqual(self._open(run='R2', status=409)['error'], 'protected_group_exists')
        # Group orders cannot use the ordinary press route.
        self.assertEqual(self.press('K', status=409)['error'], 'protected_group_request')
        self.assertEqual(self.press('U', status=409)['error'], 'protected_group_request')

    def test_dispatch_window_f_pending_g_accepted(self):
        self.prepare(('A', 'B', 'C', 'D', 'E'), booklets=('K', 'U', 'V', 'F', 'G'))
        for sheet, um in (('E', 165),):
            self.sample(sheet, um=um)
        self.dispatch('K', ['A', 'B', 'C'])
        self.dispatch('U', ['A', 'B'])
        self.dispatch('V', ['D'])
        self._open()
        f = self.dispatch('F', ['C'])
        g = self.dispatch('G', ['E'])
        self.assertEqual(f['status'], 'pending')
        self.assertIsNone(f['receipt'])
        self.assertEqual(g['status'], 'accepted')
        self.assertEqual(g['receipt']['candidates'], ['E'])
        # After terminal reconciliation the pending order can continue with the
        # original number and is judged against the real consumed paper.
        self._step(1)
        self._step(2)
        self._reconcile()
        again = self.dispatch('F', ['C'])
        self.assertEqual(again['status'], 'unavailable')


class TestProtectedFixtureOffline(unittest.TestCase):
    """The fixture's real loopback server, desk removal and dropped replies."""

    def test_dropped_reply_offline_desk_restart_and_example3_adjudication(self):
        with tempfile.TemporaryDirectory(prefix='prot-test-fixture-') as directory:
            with running(directory) as (server, client):
                seed(client, 'ABCD', {'K': 'ABC', 'U': 'AB', 'V': 'D'})
                client.call('/inputs', {
                    'batch': 'P', 'specifications': [],
                    'sheets': [{'sheet': 'E', 'position': 4, 'imprint_ok': True}],
                    'booklets': [
                        {'booklet': 'F', 'booklet_type': 'tactile'},
                        {'booklet': 'G', 'booklet_type': 'tactile'},
                    ],
                })
                client.call('/samples', {'batch': 'P', 'sheet': 'E', 'booklet_type': 'tactile',
                                          'thickness_um': 165, 'mark_ok': True})
                opened = client.call('/protected-runs',
                                     {'run': 'R1', 'shift': 'day', 'requests': ['D-K', 'D-U']})
                self.assertEqual(opened['status'], 'ready')
                f = client.call('/dispatch', {'shift': 'day', 'booklet': 'F',
                                               'request': 'D-F', 'candidates': ['C']})
                g = client.call('/dispatch', {'shift': 'day', 'booklet': 'G',
                                               'request': 'D-G', 'candidates': ['E']})
                self.assertEqual(f['status'], 'pending')
                self.assertEqual(g['status'], 'accepted')

                with without_desk(server):
                    dropped = client.call('/protected-runs/R1/step', {'step': 1}, drop_reply=True)
                    self.assertIsNone(dropped)
                    # Machine-only query still works with the desk library gone.
                    view = client.call('/protected-runs/R1/press')
                    self.assertEqual(view['receipts'][0]['sheet'], 'C')
                    with closing(open_database(server.machine_path)) as machine:
                        self.assertEqual(
                            machine.execute('SELECT quality FROM protected_steps').fetchone()['quality'],
                            'pass')

                replay = client.call('/protected-runs/R1/step', {'step': 1})
                self.assertEqual((replay['sheet'], replay['sequence'], replay['operation']),
                                 ('C', 1, 'R1-S1'))
                mid = client.call('/protected-runs/R1/reconcile', {}, status=202)
                self.assertEqual(mid['status'], 'ready')
                client.call('/protected-runs/R1/step', {'step': 2})
                rec = client.call('/protected-runs/R1/reconcile', {})
                self.assertEqual(rec['result'], 'complete')
                k = next(r for r in rec['receipts'] if r['booklet'] == 'K')
                accepted = client.call('/deliveries', {
                    'booklet': 'K', 'sheet': k['sheet'], 'operation': k['operation'],
                    'imprint_id': k['imprint_id']})
                self.assertEqual(accepted['status'], 'accepted')
                sealed = client.call('/seals', {'shift': 'day', 'seal': 'close-ex3'})
                self.assertEqual([b['booklet'] for b in sealed['booklets']], ['K'])

            # Reopen the same temporary database with a fresh server.
            with running(directory) as (_, client2):
                self.assertEqual(client2.call('/archive/K')['origin']['sheet'], 'C')
                rec2 = client2.call('/protected-runs/R1/reconcile', {})
                self.assertEqual(rec2['status'], 'reconciled')
                takes = client2.call('/machine/takes?batch=P')['takes']
                self.assertEqual([t['sheet'] for t in takes], ['C', 'A'])


if __name__ == '__main__':
    unittest.main()
