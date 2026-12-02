from tests.support import HttpCase


class TestHandover(HttpCase):
    def test_wrong_sheet(self):
        self.prepare(('A', 'B'))
        self.dispatch('K', ['A', 'B'])
        printed = self.press('K')
        refusal = self.deliver(printed, sheet='B')
        self.assertEqual((refusal['status'], refusal['reason']), ('refused', 'wrong_sheet'))
        self.assertNotIn('acceptance_id', refusal)
        self.assertEqual(self.call('/deliveries/K'), refusal)
        self.assertEqual(self.seal()['booklets'], [])
        self.assertEqual(self.call('/archive/K', status=404)['error'], 'unknown_archived_booklet')

    def test_corrected_scan(self):
        self.prepare(('A', 'B'))
        self.dispatch('K', ['A', 'B'])
        printed = self.press('K')
        self.assertEqual(self.deliver(printed, sheet='B')['reason'], 'wrong_sheet')
        self.restart()
        self.assertEqual(self.call('/deliveries/K')['reason'], 'wrong_sheet')
        accepted = self.deliver(printed)
        self.assertEqual((accepted['acceptance_id'], accepted['sheet']), ('acceptance/K', 'A'))
        self.assertEqual(self.deliver(printed), accepted)
        self.assertEqual(self.deliver(printed, sheet='B', status=409)['error'], 'acceptance_conflict')
        self.assertEqual(self.seal()['booklets'][0]['origin'], accepted)

    def test_impression_quality_and_identity(self):
        self.prepare(('A', 'B'), failed_imprints=('A',))
        self.dispatch('K', ['A'])
        self.dispatch('U', ['B'])
        bad = self.press('K')
        good = self.press('U')
        self.assertEqual(bad['impression']['quality'], 'fail')
        self.assertEqual(self.deliver(bad)['reason'], 'failed_impression')
        self.assertEqual(self.deliver(good, booklet='K')['reason'], 'wrong_operation')
        wrong_impression = {'booklet': 'U', 'sheet': 'B', 'operation': 'M-U',
                            'imprint_id': bad['impression']['imprint_id']}
        self.assertEqual(self.call('/deliveries', wrong_impression)['reason'], 'wrong_impression')
        self.assertEqual(self.deliver(good)['status'], 'accepted')
        self.assertEqual([item['booklet'] for item in self.seal()['booklets']], ['U'])

    def test_sealed_shift(self):
        self.prepare(('A', 'B', 'C', 'D'))
        self.dispatch('U', ['B'])
        self.dispatch('K', ['A'])
        self.dispatch('V', ['C'])
        self.dispatch('F', ['D'])
        urgent = self.deliver(self.press('U'))
        first = self.deliver(self.press('K'))
        self.press('V')
        sealed = self.seal()
        self.assertEqual(sealed['booklets'], [
            {'booklet': 'K', 'seal': 'close-day', 'origin': first},
            {'booklet': 'U', 'seal': 'close-day', 'origin': urgent},
        ])
        self.assertEqual((first['batch'], first['sheet'], first['sequence'], first['acceptance_id']),
                         ('P', 'A', 2, 'acceptance/K'))
        self.restart()
        self.prepare(('A',), booklets=('N',), batch='Q', shift='evening')
        self.dispatch('N', ['A'], shift='evening')
        self.deliver(self.press('N', shift='evening'))
        self.assertEqual(self.seal('evening', 'close-evening')['batch'], 'Q')
        self.assertEqual(self.call('/archive/K'), sealed['booklets'][0])
        self.assertEqual(self.call('/seals/close-day'), sealed)
        self.assertEqual(self.seal(), sealed)
        self.assertEqual(self.seal('evening', 'close-day', status=409)['error'], 'seal_conflict')
        self.assertEqual(self.seal('day', 'another-close', status=409)['error'], 'shift_already_sealed')
        self.assertEqual(self.seal('unknown', 'new', status=404)['error'], 'unknown_shift')
        self.assertEqual(self.call('/archive/V', status=404)['error'], 'unknown_archived_booklet')
        self.assertEqual(self.call('/archive/F', status=404)['error'], 'unknown_archived_booklet')
        self.assertEqual(self.call('/archive/unknown', status=404)['error'], 'unknown_archived_booklet')

    def test_snapshot_stays_fixed_after_later_acceptance(self):
        self.prepare(('A',))
        self.dispatch('K', ['A'])
        printed = self.press('K')
        before = self.seal()
        self.assertEqual(before['booklets'], [])
        self.assertEqual(self.deliver(printed)['status'], 'accepted')
        self.assertEqual(self.seal(), before)
        self.assertEqual(self.call('/archive/K', status=404)['error'], 'unknown_archived_booklet')
