"""Read ephemeral Codex worker counters without retaining tasks or messages."""
import datetime as dt
import json
from pathlib import Path
import uuid


def _stamp(value):
    try:
        result = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result.timestamp() if result.tzinfo else None
    except (TypeError, ValueError, AttributeError):
        return None


def _usage(value):
    if not isinstance(value, dict):
        return None
    keys = {'inputTokens': 'input', 'outputTokens': 'output', 'totalTokens': 'total'}
    if any(not isinstance(value.get(k), int) or isinstance(value[k], bool) or value[k] < 0 for k in keys):
        return None
    result = {v: value[k] for k, v in keys.items()}
    if result['input'] + result['output'] != result['total']:
        return None
    cached = value.get('cachedInputTokens')
    result['cached'] = cached if isinstance(cached, int) and not isinstance(cached, bool) and 0 <= cached <= result['input'] else None
    return result


def _normalize(report, modified, tz):
    if not isinstance(report, dict):
        return None
    try:
        owner = str(uuid.UUID(report.get('threadId')))
    except (ValueError, TypeError, AttributeError):
        return None
    model = report.get('resolvedModel') or report.get('model')
    if not isinstance(model, str) or not model.startswith(('kimi-', 'deepseek-')):
        return None
    started = _stamp(report.get('startedAt'))
    updated = _stamp(report.get('updatedAt')) or _stamp(report.get('finishedAt')) or modified
    if started is None or updated < started:
        return None
    rows = []
    usage_by_day = report.get('usageByDay')
    if isinstance(usage_by_day, dict):
        for day, value in usage_by_day.items():
            try:
                date = dt.date.fromisoformat(day)
                if date.isoformat() != day:
                    continue
            except (TypeError, ValueError):
                continue
            counters = _usage(value)
            if counters:
                stamp = dt.datetime.combine(date, dt.time(), tz).timestamp()
                rows.append({'date': day, 'timestamp': min(updated, max(started, stamp)), **counters})
    else:
        usage = report.get('tokenUsage')
        counters = _usage(usage.get('total')) if isinstance(usage, dict) else None
        # Old reports have only lifetime totals. Attribute them to a day only
        # when the entire task fits that local calendar day.
        if counters and dt.datetime.fromtimestamp(started, tz).date() == dt.datetime.fromtimestamp(updated, tz).date():
            rows = [{'date': dt.datetime.fromtimestamp(updated, tz).date().isoformat(), 'timestamp': updated, **counters}]
    missing = not rows and report.get('status') not in ('starting', 'running')
    if not rows and isinstance(report.get('tokenUsage'), dict):
        missing = True  # Cross-day legacy totals cannot be invented as today's.
    return {'thread_id': owner, 'model': model, 'started': started, 'updated': updated,
            'rows': rows, 'missing': missing}


class WorkerUsage:
    def __init__(self, codex_home):
        self.root = Path(codex_home)/'yurui-mixed'
        self.cache = self.root/'worker-usage-cache.json'
        self.states = {}
        try:
            saved = json.loads(self.cache.read_text(encoding='utf-8'))
            if isinstance(saved, dict):
                self.states = saved
        except (OSError, ValueError):
            pass

    def read(self, now):
        paths = set((self.root/'worker-usage').glob('*.json'))
        try:
            sources = json.loads((self.root/'usage-sources.json').read_text(encoding='utf-8'))
            for value in sources.get('report_paths', []):
                if isinstance(value, str):
                    paths.add(Path(value))
            for value in sources.get('report_roots', []):
                if isinstance(value, str) and Path(value).is_dir():
                    paths.update(Path(value).rglob('*report*.json'))
        except (OSError, ValueError, AttributeError):
            pass
        changed = False
        for path in sorted(paths):
            try:
                if path.stat().st_size > 4*1024*1024:
                    continue
                value = _normalize(json.loads(path.read_text(encoding='utf-8-sig')), path.stat().st_mtime, now.tzinfo)
            except (OSError, ValueError):
                continue  # Retry a report being written; retain last counters.
            if value is None or value['updated'] > now.timestamp():
                continue
            owner = value['thread_id']
            previous = self.states.get(owner)
            if previous:
                # Repeated snapshots and copied reports must not add tokens.
                if previous.get('updated', 0) > value['updated']:
                    continue
                by_date = {row['date']: row for row in previous.get('rows', [])}
                for row in value['rows']:
                    old = by_date.get(row['date'])
                    if old is None or row['total'] >= old['total']:
                        by_date[row['date']] = row
                value['rows'] = list(by_date.values())
                if value['rows']:
                    value['missing'] = False
            if previous != value:
                self.states[owner] = value
                changed = True
        if changed:
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                temporary = self.cache.with_suffix('.tmp')
                temporary.write_text(json.dumps(self.states, ensure_ascii=False), encoding='utf-8')
                temporary.replace(self.cache)
            except OSError:
                pass
        return list(self.states.values())
