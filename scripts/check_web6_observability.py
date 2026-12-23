#!/usr/bin/env python3
"""Check that WebLab 6 documentation and telemetry are available through Grafana."""
import argparse
import json
import time
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener, urlopen


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base', default='http://127.0.0.1:18086')
    base = p.parse_args().base.rstrip('/')

    def get(path):
        with urlopen(base + path, timeout=5) as response:
            return response.read(), response.headers

    spec, _ = get('/api/spec/combined.yaml')
    text = spec.decode('utf-8')
    assert '/api/v2/users:' in text and '/internal/v1/profiles/{id}:' in text
    assert '/api/v2/sessions/verify:' not in text and '/api/v2/password-recovery:' not in text
    assert '/api/v2/password-change:' not in text
    assert '/api/v2/auth/settings:' not in text
    dashboard, _ = get('/monitoring/api/dashboards/uid/mypills-web6')
    panels = {p['id']: p for p in json.loads(dashboard)['dashboard']['panels']}
    assert set(range(1, 14)) <= panels.keys(), 'dashboard panels missing'
    for panel_id, service in ((9, 'users'), (12, 'catalog'), (13, 'cabinets')):
        assert f'{service}-.*' in panels[panel_id]['targets'][0]['expr'], f'{service} logs missing'
    with build_opener(NoRedirect).open(base + '/monitoring/explore', timeout=5) as response:
        assert response.status == 200, 'Explore is not accessible to viewers'
    _, headers = get('/api/v2/reference')
    trace = headers.get('X-Trace-ID')
    assert trace and len(trace) == 32, 'trace ID missing'
    last_error = None
    for _ in range(30):
        try:
            raw, _ = get('/monitoring/api/datasources/proxy/uid/lab6-tempo/api/traces/' + trace)
            result = json.loads(raw)
            assert result.get('batches') or result.get('resourceSpans'), 'trace empty'
            query = urlencode({'query': '{job="mypills-lab6"} |= "' + trace + '"', 'limit': 5})
            raw, _ = get('/monitoring/api/datasources/proxy/uid/lab6-loki/loki/api/v1/query_range?' + query)
            assert json.loads(raw)['data']['result'], 'matching log missing'
            query = urlencode({'query': 'up{job="mypills-lab6"} or pg_up{job="lab6-postgres"}'})
            raw, _ = get('/monitoring/api/datasources/proxy/uid/lab6-prometheus/api/v1/query?' + query)
            rows = json.loads(raw)['data']['result']
            assert len(rows) == 24 and all(float(row['value'][1]) == 1 for row in rows), 'API/DB targets not ready'
            print('PASS: общий Swagger, панели, 18 API, 6 БД, трасса и связанный журнал')
            return
        except Exception as exc:
            last_error = exc
            time.sleep(1)
    raise RuntimeError(f'не удалось проверить мониторинг: {last_error}')


if __name__ == '__main__':
    main()
