#!/usr/bin/env python3
"""Check WebLab 6 on a disposable stand; optional tests temporarily stop containers."""
import argparse
import datetime
from collections import Counter
from http.cookiejar import CookieJar
import json
import subprocess
import time
import uuid
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

ILLNESS = '00000000-0000-4000-8000-000000000041'
MEDICINE = '00000000-0000-4000-8000-000000000042'

class Checks:
    def __init__(self, base, project):
        self.base = base.rstrip('/')
        self.compose = ['docker', 'compose', '-p', project, '-f', 'docker-compose.lab6.yaml']
        self.browser = build_opener(HTTPCookieProcessor(CookieJar()))
        self.plain = build_opener()
        self.token = None

    def call(self, method, path, payload=None, expected=200, browser=True):
        headers = {'Content-Type': 'application/json'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        request = Request(self.base + path, method=method, headers=headers,
                          data=json.dumps(payload).encode() if payload is not None else None)
        try:
            response = (self.browser if browser else self.plain).open(request, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            status, response_headers, raw = response.status, response.headers, response.read()
        if status != expected:
            raise RuntimeError(f'{method} {path}: expected {expected}, got {status}: {raw.decode(errors="replace")}')
        data = json.loads(raw) if raw and 'application/json' in response_headers.get('Content-Type', '') else None
        print(f'{status} {method} {path}', flush=True)
        return data, response_headers

    def run(self):
        unique = uuid.uuid4().hex
        user, _ = self.call('POST', '/api/v2/users', {
            'login': 'web6_' + unique, 'email': unique + '@example.test',
            'password': uuid.uuid4().hex, 'age': 30, 'weight': 70,
        }, 201)
        self.token = user['token']
        self.call('GET', '/api/v2/users/me')
        self.call('PATCH', '/api/v2/users/me', {'weight': 72})
        self.call('GET', '/api/v2/reference')
        self.call('GET', '/api/v2/medicines')
        self.call('POST', '/api/v2/medicines', {}, 403)
        cabinet, headers = self.call('POST', '/api/v2/cabinets', {'name': 'WebLab6 test'}, 201)
        if not headers.get('Location', '').startswith('/api/v2/'):
            raise RuntimeError('normal Location has wrong prefix')
        cid = cabinet['id']
        self.call('POST', '/api/v2/cabinets', {'name': 'WebLab6 test'}, 409)
        item, _ = self.call('POST', f'/api/v2/cabinets/{cid}/items', {
            'medicine_id': MEDICINE, 'date_of_manufacture': datetime.date.today().isoformat(),
            'quantity': 5, 'minimum_quantity': 2,
        }, 201)
        iid = item['id']
        self.cabinet_id, self.item_id = cid, iid
        self.call('GET', f'/api/v2/cabinets/{cid}/items')
        for _ in range(2):
            updated, _ = self.call('PATCH', f'/api/v2/cabinets/{cid}/items/{iid}', {'quantity': 6})
            if updated['quantity'] != 6:
                raise RuntimeError('repeated PATCH changed the result')
        recommendations, _ = self.call('GET', f'/api/v2/recommendations?illness_id={ILLNESS}')
        if not recommendations['items']:
            raise RuntimeError('recommendations unexpectedly empty')
        restock, _ = self.call('POST', '/api/v2/restock-list', {'medicine_id': MEDICINE, 'desired_quantity': 3}, 201)
        self.restock_id = restock['id']
        self.call('GET', '/api/v2/restock-list')
        owner_token = self.token
        other_id = uuid.uuid4().hex
        other, _ = self.call('POST', '/api/v2/users', {
            'login': 'web6_' + other_id, 'email': other_id + '@example.test',
            'password': uuid.uuid4().hex, 'age': 30, 'weight': 70,
        }, 201)
        self.token = other['token']
        self.call('GET', f'/api/v2/cabinets/{cid}/items', expected=404)
        self.token = owner_token
        self.call('GET', '/mirror/api/v2/users/me')
        self.call('GET', f'/mirror/api/v2/recommendations?illness_id={ILLNESS}')
        self.call('GET', '/internal/v1/units', expected=404)
        for prefix in ('', '/mirror'):
            counts = Counter()
            for _ in range(40):
                _, headers = self.call('GET', prefix + '/api/v2/reference', browser=False)
                counts[headers['X-Upstream-Addr']] += 1
            if sorted(counts.values()) != [10, 10, 20]:
                raise RuntimeError(f'{prefix}: unexpected distribution {counts}')
            print(f'{prefix or "/"}: 2:1:1 read distribution verified')

    def docker(self, *args):
        subprocess.run(self.compose + list(args), check=True, stdout=subprocess.DEVNULL)

    def readers(self):
        for role in ('users', 'catalog', 'cabinets'):
            for group in ('normal', 'mirror'):
                for number in (1, 2):
                    service = f'{role}-{group}-read-{number}'
                    result = subprocess.run(self.compose + ['exec', '-T', service, 'sh', '-ec',
                        "printf 'POST /api/v2/cabinets HTTP/1.0\\r\\nHost: localhost\\r\\nContent-Length: 0\\r\\n\\r\\n' | nc -w 5 127.0.0.1 8081"],
                        text=True, capture_output=True)
                    if result.returncode or ' 503 ' not in result.stdout or 'READ_ONLY_INSTANCE' not in result.stdout:
                        raise RuntimeError(f'{service}: read-only check failed')
        print('All 12 read-only instances reject writes')

    def failure(self):
        services = ['catalog-normal-writer', 'catalog-normal-read-1', 'catalog-normal-read-2']
        extra, _ = self.call('POST', f'/api/v2/cabinets/{self.cabinet_id}/items', {
            'medicine_id': MEDICINE, 'date_of_manufacture': (datetime.date.today() - datetime.timedelta(days=1)).isoformat(),
            'quantity': 1, 'minimum_quantity': 0,
        }, 201)
        try:
            self.docker('stop', *services)
            path = f'/api/v2/cabinets/{self.cabinet_id}/items/{self.item_id}'
            self.call('GET', f'/api/v2/cabinets/{self.cabinet_id}/items')
            self.call('PATCH', path, {'quantity': 7})
            self.call('GET', '/api/v2/restock-list')
            self.call('PATCH', f'/api/v2/restock-list/{self.restock_id}', {'desired_quantity': 4})
            self.call('DELETE', f'/api/v2/restock-list/{self.restock_id}', expected=204)
            self.call('GET', f'/api/v2/recommendations?illness_id={ILLNESS}', expected=503)
            self.call('DELETE', f'/api/v2/cabinets/{self.cabinet_id}/items/{extra["id"]}', expected=204)
        finally:
            self.docker('start', *services)
        for attempt in range(30):
            try:
                result, _ = self.call('GET', f'/api/v2/recommendations?illness_id={ILLNESS}')
                if not result['items']:
                    raise RuntimeError('recommendations unexpectedly empty')
                # This unauthenticated write is rejected before the handler;
                # unlike a successful GET, 401 also proves that the writer
                # route no longer points at a read-only instance (503).
                saved_token = self.token
                self.token = None
                try:
                    self.call('POST', '/api/v2/medicines', {}, expected=401)
                finally:
                    self.token = saved_token
                return
            except (OSError, RuntimeError):
                if attempt == 29:
                    raise
                time.sleep(1)

    def admin(self):
        unique = uuid.uuid4().hex
        password = uuid.uuid4().hex
        self.token = None
        account, _ = self.call('POST', '/api/v2/users', {
            'login': unique, 'email': unique + '@example.test',
            'password': password, 'age': 30, 'weight': 70,
        }, 201)
        user_id = str(uuid.UUID(account['user']['id']))
        result = subprocess.run(self.compose + ['exec', '-T', 'users-db', 'sh', '-ec',
                                'exec psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'],
                                input=f"UPDATE users SET is_admin=true WHERE id='{user_id}';",
                                text=True, capture_output=True)
        if result.returncode:
            raise RuntimeError('failed to grant test administrator role: ' + result.stderr)
        login, _ = self.call('POST', '/api/v2/sessions', {'login': unique, 'password': password})
        self.token = login['token']
        medicine, _ = self.call('POST', '/api/v2/medicines', {
            'name': 'WebLab6 test ' + unique, 'expire_time': 24,
            'is_prescription': False, 'method_of_application': 'oral',
            'effect_on_pregnant': False, 'effect_on_driver': False,
            'form_id': '00000000-0000-4000-8000-000000000021',
            'unit_id': '00000000-0000-4000-8000-000000000022',
            'indications': [ILLNESS], 'contraindications': [],
            'substances': [{'id': '00000000-0000-4000-8000-000000000046', 'concentration': 500}],
            'dosages': [{'type': 'age', 'value_from': 18, 'value_to': 120,
                         'dosage_value': 1, 'number_of_doses_per_day': 2}],
        }, 201)
        self.call('PATCH', '/api/v2/medicines/' + medicine['id'], {'expire_time': 30})
        cabinet, _ = self.call('POST', '/api/v2/cabinets', {'name': 'Проверка удаления'}, 201)
        path = f'/api/v2/cabinets/{cabinet["id"]}/items'
        self.call('POST', path, {'medicine_id': medicine['id'],
                  'date_of_manufacture': datetime.date.today().isoformat(),
                  'quantity': 5, 'minimum_quantity': 1}, 201)
        self.call('POST', '/api/v2/restock-list', {'medicine_id': medicine['id'], 'desired_quantity': 3}, 201)
        self.call('DELETE', '/api/v2/medicines/' + medicine['id'], expected=204)
        items, _ = self.call('GET', path)
        if not any(item['medicine_id'] == medicine['id'] and item['medicine_name'] == medicine['name'] for item in items['items']):
            raise RuntimeError('позиция аптечки исчезла после удаления из каталога')
        restock, _ = self.call('GET', '/api/v2/restock-list')
        if not any(item['medicine_id'] == medicine['id'] for item in restock['items']):
            raise RuntimeError('позиция пополнения исчезла после удаления из каталога')
        self.call('POST', path, {'medicine_id': medicine['id'],
                  'date_of_manufacture': (datetime.date.today() - datetime.timedelta(days=1)).isoformat(),
                  'quantity': 1, 'minimum_quantity': 0}, expected=404)
        recommendations, _ = self.call('GET', f'/api/v2/recommendations?illness_id={ILLNESS}')
        if any(item['medicine_id'] == medicine['id'] for item in recommendations['items']):
            raise RuntimeError('удалённый препарат попал в рекомендации')

    def replay(self, action):
        query = {'pause': 'SELECT pg_wal_replay_pause()', 'resume': 'SELECT pg_wal_replay_resume()'}[action]
        for role in ('users', 'catalog', 'cabinets'):
            self.docker('exec', '-T', role + '-db-replica', 'sh', '-ec',
                        'PGPASSWORD="$POSTGRES_PASSWORD" psql -X -qAt -v ON_ERROR_STOP=1 '
                        '-U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"', 'sh', query)

    def mirror_lag(self):
        try:
            self.replay('pause')
            unique = uuid.uuid4().hex
            self.token = None
            user, headers = self.call('POST', '/mirror/api/v2/users', {
                'login': 'mirror_' + unique, 'email': unique + '@example.test',
                'password': uuid.uuid4().hex, 'age': 30, 'weight': 70,
            }, 201)
            if not headers.get('Location', '').startswith('/mirror/api/v2/'):
                raise RuntimeError('mirror Location has wrong prefix')
            self.token = user['token']
            cabinet, _ = self.call('POST', '/mirror/api/v2/cabinets', {'name': 'Lag test'}, 201)
            self.call('POST', f'/mirror/api/v2/cabinets/{cabinet["id"]}/items', {
                'medicine_id': MEDICINE, 'date_of_manufacture': datetime.date.today().isoformat(),
                'quantity': 5, 'minimum_quantity': 2,
            }, 201)
            result, _ = self.call('GET', f'/mirror/api/v2/recommendations?illness_id={ILLNESS}')
            if not result['items']:
                raise RuntimeError('mirror did not read newly written data')
        finally:
            self.replay('resume')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base', default='http://127.0.0.1:18086')
    p.add_argument('--project', default='mypills-lab6-check')
    p.add_argument('--failure', action='store_true', help='temporarily stop the three normal catalog instances')
    p.add_argument('--replica-lag', action='store_true', help='temporarily pause WAL replay on all three replicas')
    p.add_argument('--admin', action='store_true', help='create and promote a temporary test administrator')
    p.add_argument('--readers', action='store_true', help='check that every read-only instance rejects writes')
    args = p.parse_args()
    checks = Checks(args.base, args.project)
    checks.run()
    if args.readers:
        checks.readers()
    if args.failure:
        checks.failure()
    if args.admin:
        checks.admin()
    if args.replica_lag:
        checks.mirror_lag()
    print('PASS: WebLab 6 checks')

if __name__ == '__main__':
    main()
