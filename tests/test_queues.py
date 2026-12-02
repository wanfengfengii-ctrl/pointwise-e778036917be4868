from tests.support import HttpCase


class TestQueues(HttpCase):
    def _entry(self, role, booklet):
        return next(entry for entry in self.queue(role)['entries'] if entry['booklet'] == booklet)

    def test_role_progress(self):
        self.prepare(('A', 'B'), measure=False)
        self.assertEqual([row['stage'] for row in self.queue('sampling')['sheets']], ['actionable', 'actionable'])
        self.sample('A')
        self.sample('B')
        self.assertEqual([row['stage'] for row in self.queue('sampling')['sheets']], ['done', 'done'])
        self.assertEqual(self._entry('dispatch', 'K')['reason'], 'awaiting_request')
        self.dispatch('K', ['A', 'B'])
        self.assertEqual(self._entry('dispatch', 'K')['stage'], 'done')
        self.assertEqual(self._entry('press', 'K')['reason'], 'ready_to_feed')
        self.interrupt('after_reply', 'M-K')
        self.press('K')
        self.assertEqual(self._entry('press', 'K')['stage'], 'pending')
        self.assertEqual(self.dispatch('F', ['A'])['status'], 'pending')
        self.assertEqual(self._entry('dispatch', 'F')['stage'], 'pending')
        self.reconcile('K')
        self.assertEqual(self._entry('press', 'K')['stage'], 'done')
        self.assertEqual(self._entry('handover', 'K')['stage'], 'actionable')
        self.assertEqual(self.call('/shifts/day/queues/invalid', status=404)['error'], 'unknown_role')
        self.assertEqual(self.call('/shifts/unknown/queues/press', status=404)['error'], 'unknown_shift')

    def test_queue_after_refusal(self):
        self.prepare(('A', 'B'))
        self.dispatch('K', ['A', 'B'])
        printed = self.press('K')
        self.assertEqual(self._entry('handover', 'K')['reason'], 'ready_to_scan')
        self.assertEqual(self.deliver(printed, sheet='B')['status'], 'refused')
        waiting = self._entry('handover', 'K')
        self.assertEqual((waiting['stage'], waiting['reason'], waiting['archived']), ('pending', 'wrong_sheet', False))
        self.deliver(printed)
        completed = self._entry('handover', 'K')
        self.assertEqual((completed['stage'], completed['reason'], completed['archived']), ('done', 'accepted', False))
        self.seal()
        self.assertTrue(self._entry('handover', 'K')['archived'])
