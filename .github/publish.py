"""Fetch only enabled school reports with a job-scoped OIDC token."""
import hashlib
import json
import os
import re
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

ENDPOINT = 'https://functions.yandexcloud.net/d4e9a82ehhkam53vcsit'
CUBE = 'it-cube_participants_count'


def fetch():
    url = os.environ['ACTIONS_ID_TOKEN_REQUEST_URL'] + '&audience=lmsweb-statistics'
    req = Request(url, headers={'Authorization': 'Bearer ' + os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']})
    with urlopen(req, timeout=15) as response:
        token = json.load(response)['value']

    def read(view):
        headers = {'X-Workflow-Token': token, 'X-Statistics-View': view}
        with urlopen(Request(ENDPOINT, headers=headers), timeout=40) as response:
            return json.load(response)

    schools = read('index')
    if not isinstance(schools, list) or not schools or not all(
            isinstance(k, str) and re.fullmatch('[a-f0-9]{16}', k) for k in schools):
        raise ValueError('Invalid registry')
    # Fetch each complete snapshot separately to stay under the function response limit.
    return {school: read(school)[school] for school in schools}


def combine(groups):
    events = {}
    for school, rows in sorted(groups.items()):
        for event in rows:
            key = event['event_id']
            if key not in events:
                events[key] = deepcopy(event)
                continue
            row = events[key]
            if any(row[k] != event[k] for k in ('name', 'level', 'date', 'direction')):
                raise ValueError('Different events share an ID')
            row['participants_count'] += event['participants_count']
            for result, n in event['results'].items():
                row['results'][result] += n
            row[CUBE] = None if None in (row[CUBE], event[CUBE]) else row[CUBE] + event[CUBE]
            row['results_updated_at'] = max(row['results_updated_at'] or '', event['results_updated_at'] or '') or None
    return list(events.values())


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf8')


def without_fixtures(school, rows):
    # The cloud can resend the original pilot data. Only retire matching school/id/name triples.
    excluded = Path(__file__).with_name('retired-fixtures.sha256').read_text('ascii').splitlines()
    if len(excluded) != 92 or not all(re.fullmatch('[a-f0-9]{64}', key) for key in excluded):
        raise ValueError('Invalid pilot exclusions')
    blocked = set(excluded)
    return [row for row in rows if hashlib.sha256(
        (school + '|' + row['event_id'] + '|' + row['name']).encode()).hexdigest() not in blocked]


def publish(reports):
    if not reports or not all(re.fullmatch('[a-f0-9]{16}', k) for k in reports):
        raise ValueError('Invalid registry')
    now = datetime.now(timezone(timedelta(hours=7)))
    year = now.year - (now.month < 9)
    index = {'schema_version': 2, 'academic_year': f'{year}-{year+1}', 'schools': {}}
    for group in ('current', 'archive'):
        groups = {}
        for school, report in sorted(reports.items()):
            rows = report[group] if group == 'archive' or report['year'] == year else []
            rows = without_fixtures(school, rows)
            groups[school] = rows
            path = f'schools/{school}/{group}/events.json'
            index['schools'].setdefault(school, {})[group] = path
            save('v2/' + path, rows)
        save(group + '/events.json', combine(groups))
    save('v2/index.json', index)
    for path in Path('v2/schools').glob('*/*/events.json'):
        if re.fullmatch('[a-f0-9]{16}', path.parent.parent.name) and path.parent.parent.name not in reports:
            path.unlink()
    print('Published school count:', len(reports))


if __name__ == '__main__':
    publish(fetch())
