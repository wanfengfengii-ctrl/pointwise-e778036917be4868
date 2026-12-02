import json
from pathlib import Path

from tests.support import HttpCase


class TestWorkdayHttp(HttpCase):
    def test_full_day_and_next_shift(self):
        samples = Path(__file__).resolve().parent.parent / 'samples'
        scenario = json.loads((samples / 'workday.json').read_text(encoding='utf-8'))
        expected = json.loads((samples / 'expected.json').read_text(encoding='utf-8'))
        results = {}
        for step in scenario:
            results[step['id']] = self.call(step['path'], step.get('body'))
        for check in expected:
            with self.subTest(step=check['step'], path=check['path']):
                value = results[check['step']]
                for key in check['path']:
                    value = value[key]
                self.assertEqual(value, check['value'])
        self.restart()
        self.assertEqual(self.call('/archive/field-guide'), results['archive'])
        self.assertEqual(self.call('/press/Morning-print'), results['press'])
        self.assertEqual(self.call('/seals/morning-close'), results['seal'])
