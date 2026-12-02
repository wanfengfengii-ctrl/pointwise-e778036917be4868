import json
from concurrent.futures import ThreadPoolExecutor

from tests.support import HttpCase


class TestDispatch(HttpCase):
    def _two_sheets(self, paper_order, k_sheet, u_sheet, fixed_final):
        self.prepare(paper_order)
        self.dispatch('K', ['A', 'B'])
        self.interrupt('after_reply', 'M-K')
        self.assertEqual(self.press('K')['status'], 'pending')

        fixed = self.dispatch('F', ['A'])
        urgent = self.dispatch('U', ['B', 'A', 'B'])
        excess = self.dispatch('V', ['A', 'B'])
        states = {key: value['status'] for key, value in [('F', fixed), ('U', urgent), ('V', excess)]}
        expected_states = {'F': 'pending', 'U': 'accepted', 'V': 'unavailable'}
        self.assertEqual(states, expected_states)
        self.assertIsNone(fixed['receipt'])
        self.assertIsNone(excess['receipt'])
        self.assertEqual(urgent['receipt']['candidates'], ['A', 'B'])
        self.assertEqual(self.dispatch('U', ['A', 'B'])['receipt'], urgent['receipt'])
        self.assertEqual(self.dispatch('U', ['A'], status=409)['error'], 'request_conflict')
        self.assertEqual(self.press('U')['status'], 'pending')
        self.assertEqual(self.press('V', operation='M-U', status=409)['error'], 'operation_conflict')

        self.restart()
        self.assertEqual(self.call('/dispatch/D-F')['status'], 'pending')
        k_take = self.reconcile('K')
        actual_u = self.press('U')
        self.assertEqual(self.dispatch('F', ['A'])['status'], fixed_final)
        self.assertEqual(self.call('/dispatch/D-U')['receipt'], urgent['receipt'])
        self.assertEqual([(take['booklet'], take['sheet'], take['sequence']) for take in self.takes()],
                         [('K', k_sheet, 1), ('U', u_sheet, 2)])
        for result in (k_take, actual_u):
            self.assertEqual(self.deliver(result)['status'], 'accepted')
        archived = self.seal()['booklets']
        actual_origin = {item['booklet']: item['origin']['sheet'] for item in archived}
        expected_origin = {'K': k_sheet, 'U': u_sheet}
        self.assertEqual(actual_origin, expected_origin)
        print('POINTWISE_SCENARIO ' + json.dumps({
            'case_id': 'V5.exclusive_outcomes',
            'input': {'positions': paper_order, 'K': ['A', 'B'], 'F': ['A'], 'U': ['A', 'B'], 'V': ['A', 'B']},
            'expected': expected_states,
            'actual': states,
            'downstream_expected': expected_origin,
            'downstream_actual': actual_origin,
            'code_paths': ['dispatch/promises.py', 'dispatch/matching.py', 'press/feed.py', 'handover/archive.py'],
            'oracle': 'One of A and B is taken by K. Only the other can go to U. F cannot be promised in both outcomes and there is no third sheet for V.',
        }, sort_keys=True), flush=True)

    def test_pending_alternatives(self):
        self._two_sheets(('A', 'B'), 'A', 'B', 'unavailable')

    def test_pending_alternatives_reverse(self):
        self._two_sheets(('B', 'A'), 'B', 'A', 'unavailable')

    def test_pending_fixed_request_can_be_accepted(self):
        self.prepare(('B', 'A'))
        self.dispatch('K', ['A', 'B'])
        self.interrupt('after_reply', 'M-K')
        self.assertEqual(self.press('K')['status'], 'pending')
        self.assertEqual(self.dispatch('F', ['A'])['status'], 'pending')
        self.assertEqual(self.reconcile('K')['take']['sheet'], 'B')
        self.assertEqual(self.dispatch('F', ['A'])['status'], 'accepted')
        self.assertEqual(self.press('F')['take']['sheet'], 'A')

    def _three_sheets(self, order, k_sheet, u_sheet, first):
        self.prepare(order)
        self.assertEqual(self.dispatch('K', ['A', 'B'])['status'], 'accepted')
        self.interrupt('after_reply', 'M-K')
        self.assertEqual(self.press('K')['status'], 'pending')
        u_receipt = self.dispatch('U', ['A', 'B', 'C'])['receipt']
        v_receipt = self.dispatch('V', ['C'])['receipt']
        self.assertIsNotNone(u_receipt)
        self.assertIsNotNone(v_receipt)
        self.assertEqual(self.reconcile('K')['take']['sheet'], k_sheet)
        second = 'V' if first == 'U' else 'U'
        self.interrupt('after_reply', f'M-{first}')
        self.assertEqual(self.press(first)['status'], 'pending')
        self.assertEqual(self.press(second)['status'], 'pending')
        self.restart()
        result_first = self.press(first)
        result_second = self.press(second)
        outcomes = {item['take']['booklet']: item['take']['sheet'] for item in (result_first, result_second)}
        self.assertEqual(outcomes, {'U': u_sheet, 'V': 'C'})
        self.assertEqual(self.call('/press/M-U')['operation']['candidates'], [u_sheet])
        self.assertEqual(self.call('/dispatch/D-U')['receipt'], u_receipt)
        self.assertEqual(self.call('/dispatch/D-V')['receipt'], v_receipt)
        self.assertEqual([(row['booklet'], row['sequence']) for row in self.takes()], [('K', 1), (first, 2), (second, 3)])

    def test_feed_preserves_promises(self):
        self._three_sheets(('C', 'A', 'B'), 'A', 'B', 'U')

    def test_feed_preserves_promises_reverse_take(self):
        self._three_sheets(('C', 'B', 'A'), 'B', 'A', 'U')

    def test_feed_preserves_promises_reverse_delivery(self):
        self._three_sheets(('C', 'A', 'B'), 'A', 'B', 'V')

    def test_exhausted_batch(self):
        self.prepare(('A',))
        self.prepare(('Z',), booklets=(), batch='other', shift='evening')
        self.assertEqual(self.dispatch('K', ['Z'], status=400)['error'], 'invalid_candidates')
        self.assertEqual(self.dispatch('K', [], status=400)['error'], 'invalid_candidates')
        self.assertEqual(self.dispatch('K', ['missing'], status=400)['error'], 'invalid_candidates')
        self.assertEqual(self.call('/dispatch/D-K', status=404)['error'], 'unknown_request')
        first = self.dispatch('K', ['A'])['receipt']
        take = self.press('K')['take']
        second = self.dispatch('U', ['A'])
        self.assertEqual(second['status'], 'unavailable')
        self.assertIsNone(second['receipt'])
        self.assertEqual(self.dispatch('U', ['A']), second)
        self.assertEqual(self.call('/dispatch/D-K')['receipt'], first)
        self.assertEqual(self.takes(), [take])

    def test_concurrent_requests_share_one_sheet(self):
        self.prepare(('A',))
        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [workers.submit(self.dispatch, booklet, ['A']) for booklet in ['K', 'U']]
            decisions = [future.result(timeout=10) for future in futures]
        self.assertCountEqual([item['status'] for item in decisions], ['accepted', 'unavailable'])
        accepted = next(item for item in decisions if item['receipt'] is not None)
        outcome = self.press(accepted['booklet'])
        self.assertEqual(self.takes(), [outcome['take']])
