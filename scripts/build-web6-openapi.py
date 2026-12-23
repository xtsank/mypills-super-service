#!/usr/bin/env python3
"""Combine the external and private contracts for the WebLab 6 Swagger UI."""
from copy import deepcopy
from pathlib import Path
import yaml

root = Path(__file__).resolve().parent.parent
external = yaml.safe_load((root / 'docs/openapi/v2.yaml').read_text())
internal = yaml.safe_load((root / 'lab6/internal-openapi.yaml').read_text())
combined = deepcopy(external)
for path in ('/api/v2/auth/settings', '/api/v2/sessions/verify', '/api/v2/password-recovery', '/api/v2/password-change'):
    combined['paths'].pop(path, None)
registration = combined['paths']['/api/v2/users']['post']
registration['responses']['201']['description'] = 'Пользователь создан; в ответе профиль и токен.'
session = combined['paths']['/api/v2/sessions']['post']
session['summary'] = 'Войти по логину и паролю'
session['description'] = 'При успешном входе возвращаются JWT и профиль пользователя.'
session['responses']['200']['description'] = 'Вход выполнен; выдан JWT.'
for status in ('423', '429', '503'):
    session['responses'].pop(status, None)
combined['components']['schemas']['AuthResult'] = {
    'type': 'object', 'required': ['token', 'user'],
    'properties': {'token': {'type': 'string'}, 'user': {'$ref': '#/components/schemas/Profile'}}}
combined['info']['title'] = 'MyPills · внешние и внутренние вызовы'
combined['tags'] = [
    {'name': 'Пользователи · внешний API', 'description': 'Регистрация, вход и профиль.'},
    {'name': 'Каталог · внешний API', 'description': 'Лекарства и общие справочники.'},
    {'name': 'Аптечки · внешний API', 'description': 'Аптечки, пополнение и рекомендации.'},
    {'name': 'Пользователи · внутренние вызовы', 'description': 'Сервис аптечек → сервис пользователей.'},
    {'name': 'Каталог · внутренние вызовы', 'description': 'Сервисы аптечек и пользователей → каталог.'},
]
combined['info']['description'] = ('Внешние операции доступны через Nginx. Внутренние операции показаны для документации; '
    'они доступны только между сервисами и не публикуются наружу. При выборе зеркала внешний API использует /mirror.')
roles = {'users': 'Пользователи', 'sessions': 'Пользователи', 'auth': 'Пользователи',
         'password-recovery': 'Пользователи', 'password-change': 'Пользователи',
         'reference': 'Каталог', 'medicines': 'Каталог', 'cabinets': 'Аптечки',
         'recommendations': 'Аптечки', 'restock-list': 'Аптечки'}
methods = {'get', 'post', 'put', 'patch', 'delete', 'head', 'options'}
for path, definition in combined['paths'].items():
    owner = roles.get(path.split('/')[3], 'Прочее')
    for method, operation in definition.items():
        if method in methods:
            operation['tags'] = [f'{owner} · внешний API']
for section, values in internal.get('components', {}).items():
    target = combined.setdefault('components', {}).setdefault(section, {})
    for name, value in values.items():
        target['Internal' + name] = value

def fix_refs(node):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == '$ref' and isinstance(v, str) and v.startswith('#/components/'):
                parts = v.split('/'); parts[-1] = 'Internal' + parts[-1]; node[k] = '/'.join(parts)
            elif k == 'InternalToken':
                node['InternalInternalToken'] = node.pop(k)
            else:
                fix_refs(v)
    elif isinstance(node, list):
        for v in node: fix_refs(v)

for section, values in internal.get('components', {}).items():
    for name in values:
        fix_refs(combined['components'][section]['Internal' + name])
for path, definition in internal['paths'].items():
    entry = deepcopy(definition); fix_refs(entry)
    owner = 'Пользователи' if '/profiles/' in path else 'Каталог'
    for method, operation in entry.items():
        if method in methods:
            operation['tags'] = [f'{owner} · внутренние вызовы']
            operation['summary'] = {
                'getInternalProfile': 'Аптечки → пользователи: профиль для подбора',
                'getMedicinesByIllness': 'Аптечки → каталог: лекарства по заболеванию',
                'getMedicineBatch': 'Аптечки → каталог: данные лекарств по ID',
                'getInternalUnits': 'Аптечки → каталог: единицы измерения',
                'getInternalIllnesses': 'Пользователи → каталог: проверить заболевания',
                'getInternalSubstances': 'Пользователи → каталог: проверить аллергии',
            }.get(operation.get('operationId'), operation.get('summary', 'Внутренний вызов'))
            operation['description'] = ('Внутренний вызов между сервисами. Через внешний адрес Nginx выполнение недоступно.\n\n'
                                      + operation.get('description', ''))
            operation['servers'] = [{'url': '/__internal_not_public__', 'description': 'Только документация; вызывается внутри Docker'}]
            operation['security'] = [{'InternalInternalToken': []}]
    combined['paths'][path] = entry
for prefix, filename in [('/', 'combined-openapi.yaml'), ('/mirror', 'combined-openapi-mirror.yaml')]:
    doc = deepcopy(combined); doc['servers'] = [{'url': prefix, 'description': 'Внешний API'}]
    (root / 'lab6' / filename).write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False))
