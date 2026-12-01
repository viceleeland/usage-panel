"""Read the published Codex Radar four-task scores, a separate benchmark."""

import datetime as dt
from html.parser import HTMLParser
import json
import math
import re


FORMAL_MODE = '四题总分'
RADAR_LEVELS = ['ultra', 'max', 'xhigh', 'high', 'medium', 'low']
_MODEL = re.compile(r'gpt-(\d+(?:\.\d+)?)(?:-([a-z][a-z0-9]*(?:-[a-z][a-z0-9]*)*))?')
_DISPLAY_SCORE = re.compile(r'[0-9]{1,3}\.[0-9]{2}')


class _OverviewParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.capturing = False
        self.payloads = []

    def handle_starttag(self, tag, attrs):
        if tag != 'script':
            return
        attrs = dict(attrs)
        if attrs.get('id') == 'home-overview-data' and attrs.get('type') == 'application/json':
            self.capturing = True
            self.payloads.append([])

    def handle_data(self, data):
        if self.capturing:
            self.payloads[-1].append(data)

    def handle_endtag(self, tag):
        if tag == 'script':
            self.capturing = False


def parse_formal_scores(html: str) -> dict:
    """Parse the same named scores shown in the publisher's formal table."""
    parser = _OverviewParser()
    parser.feed(html)
    parser.close()
    if len(parser.payloads) != 1:
        raise ValueError('Expected one Codex Radar overview payload')

    try:
        scores = json.loads(''.join(parser.payloads[0]))['scores']
        stamp = dt.datetime.fromisoformat(scores['author_test_interval']['completed_at'].replace('Z', '+00:00'))
        round_id = scores['round_id']
        entries = scores['rows']
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError('Invalid Codex Radar scores payload') from exc
    if (scores.get('protocol') != 'codex-four-weighted-150-v2' or stamp.tzinfo is None
            or not isinstance(round_id, str) or not round_id.strip()
            or not isinstance(entries, list)):
        raise ValueError('Unsupported Codex Radar scoring protocol or round')

    rows = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError('Invalid Codex Radar score row')
        model = entry.get('model')
        effort = entry.get('effort')
        match = _MODEL.fullmatch(model) if isinstance(model, str) else None
        if match is None or effort not in RADAR_LEVELS:
            continue
        score = entry.get('score150')
        score_display = entry.get('score_display')
        if score is None and score_display in (None, '', '—'):
            continue
        if (type(score) not in (int, float) or not 0 <= score <= 150
                or not isinstance(score_display, str) or not _DISPLAY_SCORE.fullmatch(score_display)):
            raise ValueError('Invalid Codex Radar score')
        display = float(score_display)
        if not 0 <= display <= 150 or not math.isclose(display, score, rel_tol=0, abs_tol=0.005000001):
            raise ValueError('Codex Radar score differs from display score')

        version, family = match.groups()
        name = 'GPT-' + version + (' ' + family.replace('-', ' ').title() if family else '')
        levels = rows.setdefault(name, {})
        if effort in levels:
            raise ValueError('Duplicate Codex Radar model and effort')
        levels[effort] = (score, display)

    if not rows:
        raise ValueError('No formal Codex Radar model scores')
    # The formal table ranks models by the mean of available unrounded scores.
    def sort_key(item):
        name, levels = item
        return -sum(score for score, _ in levels.values()) / len(levels), name

    table = {name: [levels[level][1] if level in levels else '' for level in RADAR_LEVELS]
             for name, levels in sorted(rows.items(), key=sort_key)}
    return {'tables': {FORMAL_MODE: table}, 'formal_updated': stamp.isoformat(), 'formal_round': round_id}
