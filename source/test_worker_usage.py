import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest

from worker_usage import WorkerUsage
from usage_analytics import UsageAnalytics
from usage_view import local_model_usage
from test_usage_analytics import meta, context, modern, cumulative, usage


TZ = dt.timezone(dt.timedelta(hours=8))
NOW = dt.datetime(2026, 9, 26, 20, tzinfo=TZ)
OWNER = '00000000-0000-4000-8000-000000000001'


class WorkerUsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.root = self.home/'yurui-mixed'
        self.root.mkdir()
        self.report = self.root/'worker-usage/report.json'
        self.report.parent.mkdir()

    def write(self, total=110, **fields):
        value = dict(threadId=OWNER, model='deepseek-v4-1-flash-261017', status='running',
                     startedAt='2026-09-26T08:00:00Z', updatedAt='2026-09-26T10:00:00Z',
                     tokenUsage={'total': dict(inputTokens=total-10, outputTokens=10,
                                              cachedInputTokens=40, totalTokens=total)},
                     messages=['PRIVATE CONVERSATION'], task='PRIVATE TASK')
        value.update(fields)
        self.report.write_text(json.dumps(value), encoding='utf-8')

    def snapshot(self):
        return UsageAnalytics(self.home).read(now=NOW, since=NOW.replace(hour=0))

    def test_ephemeral_usage_is_counted_without_any_session_file(self):
        self.write()
        result = self.snapshot()
        self.assertTrue(result['available'])
        self.assertEqual(result['events'][0]['total'], 110)
        self.assertEqual(local_model_usage(result, NOW)['deepseek']['total'], 110)
        saved = (self.root/'worker-usage-cache.json').read_text(encoding='utf-8')
        self.assertNotIn('PRIVATE', saved)
        self.assertNotIn('messages', saved)

    def test_repeated_updated_and_copied_reports_are_not_added(self):
        self.write()
        reader = UsageAnalytics(self.home)
        self.assertEqual(reader.read(now=NOW)['events'][0]['total'], 110)
        self.write(total=210)
        copy = self.report.with_name('copy.json')
        copy.write_bytes(self.report.read_bytes())
        for _ in range(2):
            self.assertEqual(sum(e['total'] for e in reader.read(now=NOW)['events']), 210)
        self.assertEqual(sum(e['total'] for e in self.snapshot()['events']), 210)

    def test_normal_logs_and_worker_report_cover_the_same_thread_once(self):
        self.write(total=210)
        path = self.home/'sessions/root.jsonl'
        path.parent.mkdir()
        records = [meta(OWNER), context(model='deepseek-v4-1-flash-261017'),
                   modern(thread=OWNER), cumulative()]
        path.write_text(''.join(json.dumps(r)+'\n' for r in records), encoding='utf-8')
        result = self.snapshot()
        self.assertEqual(sum(e['total'] for e in result['events']), 210)
        self.assertEqual(local_model_usage(result, NOW)['deepseek']['total'], 210)

    def test_completed_task_with_no_counters_is_explicitly_incomplete(self):
        self.write(model='kimi-k3-1-pro-261024', tokenUsage=None, status='completed')
        group = local_model_usage(self.snapshot(), NOW)['kimi']
        self.assertEqual(group['total'], 0)
        self.assertEqual(group['unmeasured_tasks'], 1)
        self.assertTrue(group['partial'])
        self.assertFalse(group['ok'])

    def test_cross_day_legacy_total_is_not_dumped_into_today(self):
        self.write(startedAt='2026-09-25T08:00:00Z', status='completed')
        result = self.snapshot()
        self.assertEqual(result['events'], [])
        self.assertEqual(len(result['worker_coverage']), 1)

    def test_daily_ledger_preserves_midnight_and_counts_only_today(self):
        self.write(usageByDay={
            '2026-09-25': dict(inputTokens=200, outputTokens=20, totalTokens=220, cachedInputTokens=80),
            '2026-09-26': dict(inputTokens=100, outputTokens=10, totalTokens=110, cachedInputTokens=40)},
            startedAt='2026-09-25T08:00:00Z')
        self.assertEqual(local_model_usage(self.snapshot(), NOW)['deepseek']['total'], 110)

    def test_transient_report_write_and_source_removal_preserve_last_snapshot(self):
        self.write()
        self.snapshot()
        self.report.write_text('{', encoding='utf-8')
        self.assertEqual(self.snapshot()['events'][0]['total'], 110)
        self.report.unlink()
        self.assertEqual(self.snapshot()['events'][0]['total'], 110)

    def test_pending_task_without_counts_is_not_a_confirmed_missing_call(self):
        self.write(tokenUsage=None)
        result = self.snapshot()
        self.assertEqual(result['events'], [])
        self.assertEqual(result['worker_coverage'], [])

    def test_counts_cannot_go_backwards_or_double_count_reasoning(self):
        self.write(total=210)
        self.snapshot()
        self.write(total=110)
        self.assertEqual(self.snapshot()['events'][0]['total'], 210)


if __name__ == '__main__':
    unittest.main()
