import json
import unittest

from radar_formal import FORMAL_MODE, parse_formal_scores


def row(model='gpt-6.2-astra', effort='max', score=136.155, display='136.16'):
    return {'model': model, 'effort': effort, 'score150': score, 'score_display': display}


def page(*rows, protocol='codex-four-weighted-150-v2', completed_at='2026-11-30T08:55:35Z'):
    data = {'scores': {'protocol': protocol, 'round_id': 'codex-four-repeat-oauth-20261130',
                       'author_test_interval': {'completed_at': completed_at}, 'rows': list(rows)},
            'iq_reference_score': {'zh': '参考成绩 · DeepSeek Flash · Max 113.18'}}
    return ('<html><script>const a="home-overview-data";</script>'
            "<script id='home-overview-data' type='application/json'>\n"
            + json.dumps(data) + '\n</script></html>')


class FormalRadarTests(unittest.TestCase):
    def test_published_round_uses_publisher_scores_and_effort_order(self):
        result = parse_formal_scores(page(
            row('gpt-6.2-sol', 'max', 131.175, '131.18'),
            row('gpt-6.2-astra', 'low', 123.431, '123.43'), row(),
            row('gpt-6.2-astra', 'ultra', 131.179, '131.18'),
            row('gpt-6.1-terra', 'high', 97.30, '97.30'),
            row('gpt-6.3-sol', 'max', None, '—'),
        ))
        table = result['tables'][FORMAL_MODE]
        self.assertEqual(list(table), ['GPT-6.2 Sol', 'GPT-6.2 Astra', 'GPT-6.1 Terra'])
        self.assertEqual(table['GPT-6.2 Astra'], [131.18, 136.16, '', '', '', 123.43])
        self.assertEqual(table['GPT-6.2 Sol'][1], 131.18)
        self.assertEqual(table['GPT-6.1 Terra'][3], 97.30)
        self.assertEqual(result['formal_updated'], '2026-11-30T08:55:35+00:00')
        self.assertEqual(result['formal_round'], 'codex-four-repeat-oauth-20261130')

    def test_future_model_in_same_protocol_needs_no_hard_coded_list(self):
        table = parse_formal_scores(page(row('gpt-6.3-sol')))['tables'][FORMAL_MODE]
        self.assertIn('GPT-6.3 Sol', table)

    def test_changed_schema_unzoned_date_and_mismatched_score_are_rejected(self):
        for html in ('<html>502</html>', page(row(), protocol='another-benchmark'),
                     page(row(), completed_at='2026-11-30T08:55:35'), page(row(), row()),
                     page(row(score=140)), page(row(score=True)), page(row(score=151, display='151.00'))):
            with self.subTest(html=html):
                with self.assertRaises(ValueError):
                    parse_formal_scores(html)
