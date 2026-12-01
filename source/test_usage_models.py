import datetime as dt
import unittest

from usage_view import local_model_usage, model_family


class ModelUsageTests(unittest.TestCase):
    def test_unknown_and_custom_models_never_default_to_gpt(self):
        for model, expected in [(None, 'unknown'), ('', 'unknown'), ('custom-model', 'other'),
                                ('codex-auto-review', 'other'), ('openai', 'other'),
                                ('GPT-6-ASTRA', 'gpt'), ('moonshot/kimi-k3', 'kimi'),
                                ('yurui/deepseek-v4-pro', 'deepseek')]:
            with self.subTest(model=model):
                self.assertEqual(model_family(model), expected)

    def test_midnight_unknown_cache_and_read_issues_remain_scoped(self):
        now = dt.datetime(2026, 10, 27, 12, tzinfo=dt.timezone(dt.timedelta(hours=8)))
        midnight = now.replace(hour=0)
        events = [dict(timestamp=stamp, model=model, input=100, output=10, total=110, cached=cached)
                  for stamp, model, cached in [(midnight.timestamp()-1, 'kimi-k3', 40),
                                               (midnight.timestamp(), 'kimi-k3', None),
                                               (now.timestamp(), 'gpt-6-astra', 40)]]
        groups = local_model_usage({'available': True, 'events': events, 'issues': []}, now)
        self.assertEqual(groups['kimi']['total'], 110)
        self.assertIsNone(groups['kimi']['cached'])
        self.assertEqual(groups['gpt']['cached'], 40)
        self.assertTrue(groups['gpt']['ok'])


if __name__ == '__main__':
    unittest.main()
