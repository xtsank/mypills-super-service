import json
import time
import urllib.error
import urllib.request
import uuid

BASE = 'http://app:8080'

def request(method, path, body=None, token=None, expected=200):
    data = None if body is None else json.dumps(body).encode()
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        response = urllib.request.urlopen(req, timeout=10)
    except urllib.error.HTTPError as error:
        response = error
    payload = response.read()
    assert response.status == expected, (method, path, response.status, payload)
    return json.loads(payload) if payload else None

marker = uuid.uuid4().hex[:16]
user = request('POST', '/api/v2/users', {'login': 'lab8-' + marker, 'email': marker + '@example.test', 'password': 'StrongPassword123!', 'age': 30, 'weight': 70, 'is_pregnant': False, 'is_driver': False, 'allergies': [], 'illnesses': []}, expected=201)
token = user['token']
assert request('GET', '/api/v2/restock-list/price', token=token)['total'] == 0
for medicine, quantity in [('00000000-0000-4000-8000-000000000042', 1.5), ('00000000-0000-4000-8000-000000000043', 3)]:
    request('POST', '/api/v2/restock-list', {'medicine_id': medicine, 'desired_quantity': quantity}, token, 201)
result = request('GET', '/api/v2/restock-list/price', token=token)
assert result['store_id'] == 'pharmacy-a' and result['currency'] == 'RUB', result
assert result['total'] == 441 and len(result['items']) == 2, result
assert sorted((i['quantity'], i['total']) for i in result['items']) == [(2, 201), (3, 240)], result
request('GET', '/api/v2/restock-list/price', expected=401)
print('Lab 8 E2E passed:', json.dumps(result, ensure_ascii=False))
