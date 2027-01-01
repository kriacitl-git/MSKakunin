"""Offline only. Set MINATO_SOURCE to a clean v5 extraction."""
from datetime import date, datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scan


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2038, 1, 1, 5, tzinfo=tz)


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.path = self.output / 'minato-booking.json'
        self.path.write_text('stale')
        self.source = Path(os.environ['MINATO_SOURCE']).resolve()
        self.runner, self.module = scan.load_v5(self.source)

    def fake_search(self, fail=None):
        calls = []
        runner = self.runner
        module = self.module

        def collect(client, district, begin, finish):
            calls.append((district, begin, finish))
            if district == fail:
                raise TimeoutError()
            if district not in ('赤坂', '芝'):
                return []
            cases = [('2038-01-08', '17:00', '19:00', '0'),
                     ('2038-01-08', '16:59', '21:00', '0'),
                     ('2038-01-08', '17:00', '18:59', '0')]
            if district == '赤坂':
                cases += [('2038-01-09', '09:00', '12:00', '2'),
                          ('2038-01-10', '12:00', '15:00', '3'),
                          ('2038-01-11', '15:00', '18:00', 4),
                          ('2038-02-14', '15:00', '18:00', 3)]
            rows = []
            for day, start, end, flag in cases:
                if begin <= date.fromisoformat(day) <= finish:
                    record = {'useYmd': day.replace('-', ''), 'holidayFlg': flag}
                    runner.validate_json_body(json.dumps({'all': 1, 'results': [record]}).encode())
                    rows.append({'日付': day, '地区': district, '開始': start, '終了': end,
                                 '施設コード': district, '区分コード': '1', '施設名': '架空小学校',
                                 '施設・区分': '架空小学校・体育館'})
            return rows + rows

        def fake_worker(args, **opts):
            self.assertEqual(opts['timeout'], 300)
            with patch.object(module, 'HttpSearch', return_value=object()), \
                    patch.object(module, 'collect_district', collect), \
                    patch.object(runner, 'datetime', FixedClock):
                scan.worker(runner, module, Path(args[-2]))

        with patch.object(scan.subprocess, 'run', side_effect=fake_worker):
            code = scan.run(self.source, self.output)
        self.assertEqual(len(set(calls)), len(calls))
        self.assertEqual(set(d for d, *_ in calls), set(module.DISTRICTS))
        return code, json.loads((self.output / 'minato-result.json').read_bytes())

    def test_one_scan_for_line_and_booking(self):
        code, line = self.fake_search()
        self.assertEqual(code, 0)
        booking = json.loads(self.path.read_bytes())
        self.assertEqual(booking['検索開始日時'], '2038-01-01T05:00:00+09:00')
        self.assertEqual(booking['対象条件']['purpose'], 'バドミントン')
        self.assertEqual(booking['対象条件']['day_codes'], list('12345679'))
        self.assertEqual(line['対象条件']['day_codes'], ['6', '7', '9'])
        self.assertEqual([r['祝日'] for r in booking['空き枠']], [False, False, False, True, False])
        self.assertEqual([r['日付'] for r in line['空き枠']], ['2038-01-09', '2038-01-10', '2038-01-11'])
        self.assertTrue(all('祝日' not in r for r in line['空き枠']))
        self.assertEqual(line['地区別']['芝']['学校']['状態'], '空きなし')
        self.assertEqual(booking['地区別']['芝']['学校']['状態'], '空きあり')
        self.assertEqual(line['地区別']['赤坂']['学校']['件数'], 3)
        self.assertEqual(booking['地区別']['赤坂']['学校']['件数'], 4)
        from notify_v5 import changes
        new, state = changes(line, {})
        self.assertEqual(new, line['空き枠'])
        self.assertEqual(changes(line, state), ([], state))

    def test_partial_scan_preserves_line_only(self):
        code, line = self.fake_search(fail='高輪')
        self.assertEqual(code, 2)
        self.assertFalse(self.path.exists())
        self.assertEqual(len(line['空き枠']), 3)
        self.assertEqual(line['地区別']['高輪']['学校']['状態'], '確認不能')
        from notify_v5 import changes
        self.assertEqual(changes(line, {'高輪': ['old']})[1]['高輪'], ['old'])

    def test_timeout(self):
        with patch.object(scan.subprocess, 'run', side_effect=subprocess.TimeoutExpired('scan', 300)):
            self.assertEqual(scan.run(self.source, self.output), 2)
        self.assertFalse(self.path.exists())

    def test_reject_bad_manifest_before_import(self):
        (self.output / 'manifest.json').write_text('{}')
        self.assertEqual(scan.run(self.output, self.output), 2)
        self.assertFalse(self.path.exists())
        self.assertEqual(json.loads((self.output / 'minato-result.json').read_bytes())['空き枠'], [])


if __name__ == '__main__':
    unittest.main()
