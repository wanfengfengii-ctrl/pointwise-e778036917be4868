from tests.support import HttpCase


class TestStock(HttpCase):
    def test_sample_limits(self):
        self.prepare(('A', 'B', 'C', 'D', 'E', 'F'), measure=False)
        expected = {'A': (True, 'qualified'), 'B': (True, 'qualified'), 'C': (False, 'too_thin'),
                    'D': (False, 'too_thick'), 'E': (False, 'failed_mark'), 'F': (False, 'unmeasured')}
        for sheet, value, mark in [('A', 150, True), ('B', 180, True), ('C', 149, True),
                                   ('D', 181, True), ('E', 165, False)]:
            result = self.sample(sheet, value, mark)['qualification']
            self.assertEqual((result['qualified'], result['reason']), expected[sheet])
        rows = self.queue('dispatch', booklet_type='tactile')['sheets']
        self.assertEqual({row['sheet']: (row['qualified'], row['reason']) for row in rows}, expected)
        for sheet in 'CDEF':
            self.assertEqual(self.dispatch('K', [sheet], status=400)['error'], 'invalid_candidates')
        self.assertEqual(self.dispatch('K', ['A'])['status'], 'accepted')
        self.assertEqual(self.dispatch('U', ['B'])['status'], 'accepted')

    def test_repeat_intake(self):
        data = self.prepare(('A', 'B'), measure=False)
        original = self.sample('A', 160)
        user_sheet = {**data, 'specifications': [], 'sheets': [
            {'sheet': 'Z', 'position': 7, 'imprint_ok': True}], 'booklets': []}
        self.call('/inputs', user_sheet)
        custom = self.sample('Z', 175)
        for _ in range(2):
            self.restart()
            self.call('/inputs', data)
            self.assertEqual(self.call('/shifts', {'shift': 'day', 'batch': 'P'}), {'shift': 'day', 'batch': 'P'})
            self.assertEqual(self.sample('A', 160), original)
            self.assertEqual(self.sample('Z', 175), custom)
            self.assertEqual(self.sample('A', 149, status=409)['error'], 'sample_conflict')
            self.assertEqual(self.call('/shifts', {'shift': 'day', 'batch': 'other'}, status=409)['error'],
                             'shift_conflict')
            choices = {row['sheet']: row for row in self.queue('dispatch', booklet_type='tactile')['sheets']}
            self.assertEqual((choices['A']['thickness_um'], choices['A']['qualified']), (160, True))
            self.assertEqual((choices['Z']['thickness_um'], choices['Z']['qualified']), (175, True))
        self.assertEqual(self.dispatch('K', ['Z'])['status'], 'accepted')
        self.assertEqual(self.press('K')['take']['sheet'], 'Z')

    def test_invalid_measure(self):
        self.prepare(('A',), measure=False)
        invalid_spec = {'batch': 'P', 'sheets': [], 'booklets': [], 'specifications': [
            {'booklet_type': 'bad', 'min_um': 180, 'max_um': 150}]}
        self.assertEqual(self.call('/inputs', invalid_spec, status=400)['error'], 'invalid_range')
        for measure, mark in [(None, True), (True, True), (160.0, True), (-1, True), (160, 1), (160, None)]:
            with self.subTest(measure=measure, mark=mark):
                self.assertEqual(self.sample('A', measure, mark, status=400)['error'], 'invalid_input')
        missing = {'batch': 'P', 'sheet': 'A', 'booklet_type': 'tactile', 'thickness_um': 160}
        self.assertEqual(self.call('/samples', missing, status=400)['error'], 'invalid_input')
        self.assertEqual(self.sample('A', booklet_type='bad', status=404)['error'], 'unknown_booklet_type')
        self.assertEqual(self.sample('Z', status=404)['error'], 'unknown_sheet')
        self.assertEqual(self.queue('sampling')['sheets'][0]['stage'], 'actionable')
        self.assertTrue(self.sample('A')['qualification']['qualified'])

    def test_by_booklet_type(self):
        specs = [{'booklet_type': 'light', 'min_um': 150, 'max_um': 180},
                 {'booklet_type': 'heavy', 'min_um': 160, 'max_um': 190}]
        self.prepare(('A',), specifications=specs, booklets={'K': 'light', 'U': 'heavy'}, measure=False)
        self.sample('A', 155, booklet_type='light')
        for order in [('light', 'heavy'), ('heavy', 'light')]:
            results = {kind: self.queue('dispatch', booklet_type=kind)['sheets'][0] for kind in order}
            self.assertTrue(results['light']['qualified'])
            self.assertEqual(results['heavy']['reason'], 'too_thin')
            self.assertFalse(results['heavy']['qualified'])
        self.assertEqual(self.sample('A', 155, booklet_type='heavy', status=409)['error'], 'sample_conflict')
        self.assertEqual(self.dispatch('U', ['A'], status=400)['error'], 'invalid_candidates')
        self.assertEqual(self.dispatch('K', ['A'])['status'], 'accepted')
