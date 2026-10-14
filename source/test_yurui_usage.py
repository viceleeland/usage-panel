import datetime as dt
import unittest
from unittest.mock import patch
import yurui_usage as y

class YuruiTests(unittest.TestCase):
    def test_only_token_fields_retained(self):
        raw = dict(PromptTokens=100, CompletionTokens=20, TotalTokens=120, RequestCount=2, TotalCostCny=88, usage_key='private')
        self.assertEqual(y.normalize_summary(raw), dict(input=100, output=20, total=120, requests=2))

    def test_invalid_is_not_zero(self):
        for value in [None, True, -1, float('nan'), 1.5, '42']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                y.normalize_summary(dict(PromptTokens=value, CompletionTokens=0, TotalTokens=0, RequestCount=0))

    def test_zero_is_valid(self):
        self.assertEqual(y.normalize_summary(dict(PromptTokens=0, CompletionTokens=0, TotalTokens=0, RequestCount=0))['total'], 0)

    def test_dates_and_no_billing(self):
        with patch.object(y.Path, 'read_text', return_value='{"usage_key":"test","user_id":1}'), patch.object(y, 'query_summary', return_value=dict(input=1,output=2,total=3,requests=1)) as query:
            result = y.yurui_usage(dt.date(2026, 1, 2))
        self.assertTrue(result['ok'])
        self.assertEqual(query.call_args_list[0].args[1:], (dt.date(2026,1,2),dt.date(2026,1,3)))
        self.assertEqual(query.call_args_list[1].args[1:], (dt.date(2025,12,27),dt.date(2026,1,3)))

    def test_failure_retains_original_dates_and_timestamp(self):
        old={'periods':{'today':{'ok':True,'total':5,'start':'2026-01-01','updated':123}}}
        new={'ok':False,'periods':{'today':{'ok':False,'note':'offline'}}}
        result=y.retain_periods(old,new)['periods']['today']
        self.assertFalse(result['ok'])
        self.assertEqual((result['total'],result['start'],result['updated']),(5,'2026-01-01',123))

    def test_redirect_is_blocked(self):
        self.assertIsNone(y.NoRedirect().redirect_request(None,None,302,'',{},'https://example.com'))

if __name__ == '__main__': unittest.main()
