"""Read-only Yurui token summaries; billing and credentials never enter results."""
import datetime as dt
import json
import math
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ORIGIN = 'https://www.yuruitech.com.cn'
BASE = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent.parent

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def normalize_summary(raw):
    if not isinstance(raw, dict):
        raise ValueError('Invalid summary')
    result = {}
    for source, target in [('PromptTokens', 'input'), ('CompletionTokens', 'output'), ('TotalTokens', 'total'), ('RequestCount', 'requests')]:
        value = raw.get(source)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or int(value) != value:
            raise ValueError('Missing or invalid counter')
        result[target] = int(value)
    return result

def query_summary(config, start, end):
    params = urllib.parse.urlencode({'StartTime': start.isoformat()+' 00:00:00', 'EndTime': end.isoformat()+' 00:00:00', 'UserId': str(config['user_id'])})
    req = urllib.request.Request(ORIGIN+'/api/query/queryusagesummary?'+params, headers={
        'Authorization': 'Bearer '+config['usage_key'], 'CurrentUserId': str(config['user_id']), 'Accept': 'application/json'})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as response:
        return normalize_summary(json.load(response))

def yurui_usage(today=None):
    today = today or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    try:
        config = json.loads((BASE/'data/yurui.credentials.json').read_text(encoding='utf-8-sig'))
        if not config.get('usage_key') or not str(config.get('user_id', '')).isdigit():
            raise ValueError('Invalid configuration')
    except (OSError, ValueError, TypeError, AttributeError):
        return {'ok': False, 'note': '尚未配置裕瑞用量查询授权，请查看连接说明。'}
    periods = {}
    for key, start in [('today', today), ('week', today-dt.timedelta(days=6))]:
        try:
            periods[key] = {'ok': True, **query_summary(config, start, today+dt.timedelta(days=1)),
                            'start': start.isoformat(), 'end': today.isoformat(), 'updated': time.time()}
        except urllib.error.HTTPError as exc:
            periods[key] = {'ok': False, 'note': '查询授权已失效，请重新配置。' if exc.code in (401,403) else f'用量查询失败（HTTP {exc.code}）。'}
        except Exception:
            periods[key] = {'ok': False, 'note': '用量查询暂不可用，请稍后刷新。'}
    return {'ok': all(p['ok'] for p in periods.values()), 'periods': periods,
            'note': '裕瑞账户全部 API Key · 北京时间 · 上游可能延迟 · 每 5 分钟刷新'}

def retain_periods(old, new):
    result = {**new, 'periods': dict(new.get('periods', {}))}
    for key, value in old.get('periods', {}).items():
        current = result['periods'].get(key, {'ok': False, 'note': new.get('note', '')})
        if not current.get('ok') and 'total' in value:
            result['periods'][key] = {**value, **current, 'ok': False}
    return result
