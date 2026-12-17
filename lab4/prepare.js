import { request, systemTags } from './api.js';
import { credentials, SAFE, UNSAFE, stockMatches, recommendationMatches, catalogMatches } from './model.js';
import { ILLNESS } from './model.js';

const count = Number(__ENV.LAB4_USERS || 1);
const day = __ENV.LAB4_DATE;
if (!Number.isInteger(count) || count < 1 || count > 2000) throw new Error('LAB4_USERS must be 1..2000');
if (!/^\d{4}-\d{2}-\d{2}$/.test(day || '')) throw new Error('LAB4_DATE must be YYYY-MM-DD');
export const options = { vus: 1, iterations: 1, setupTimeout: '10m', systemTags };

function required(method, path, token, payload, name, status, validate) {
  const result = request(method, path, token, payload, name, status, { phase: 'preparation' });
  if (result.response.status !== status || !validate(result.body)) {
    // Never include response bodies or credentials in logs or setup data.
    throw new Error(`Preparation contract failed: ${name}, HTTP ${result.response.status}`);
  }
  return result.body;
}

export function setup() {
  const date = new Date(`${day}T00:00:00Z`);
  if (Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== day) throw new Error('Invalid date');
  date.setUTCDate(date.getUTCDate() - 7);
  const manufactured = date.toISOString().slice(0, 10);
  const users = [];
  let previous = null;
  for (let vu = 1; vu <= count; vu++) {
    const auth = credentials(vu);
    const registration = required('POST', '/api/v2/users', null, {
      ...auth, email: `${auth.login}@example.test`, age: 30, weight: 70,
      is_driver: true, is_pregnant: false, allergies: [], illnesses: [],
    }, 'register', 201, body => Boolean(body && body.token && body.user && body.user.id));
    const token = registration.token;
    const cabinet = required('POST', '/api/v2/cabinets', token, { name: 'Lab4 home cabinet' },
      'create_cabinet', 201, body => Boolean(body && body.id));
    const user = { vu, login: auth.login, user_id: registration.user.id, cabinet_id: cabinet.id, manufactured };
    for (const medicine of [SAFE, UNSAFE]) {
      const item = required('POST', `/api/v2/cabinets/${cabinet.id}/items`, token, {
        medicine_id: medicine, date_of_manufacture: manufactured, quantity: 10, minimum_quantity: 1,
      }, 'create_item', 201, body => Boolean(body && body.id && body.cabinet_id === cabinet.id));
      user[medicine === SAFE ? 'safe_item_id' : 'unsafe_item_id'] = item.id;
    }
    required('POST', '/api/v2/sessions', null, auth, 'login_probe', 200,
      body => Boolean(body && body.token && body.user && body.user.id === user.user_id));
    required('GET', '/api/v2/users/me', null, null, 'missing_token_probe', 401,
      body => Boolean(body && body.code === 'UNAUTHORIZED'));
    required('PATCH', `/api/v2/cabinets/${cabinet.id}/items/${user.safe_item_id}`, token,
      { quantity: -1 }, 'negative_quantity_probe', 400, body => Boolean(body && body.code === 'INVALID_INPUT'));
    required('GET', `/api/v2/cabinets/${cabinet.id}/items?limit=20`, token, null,
      'stock_probe', 200, body => stockMatches(body, user, 10));
    required('GET', `/api/v2/recommendations?illness_id=${ILLNESS}&cabinet_id=${cabinet.id}`, token,
      null, 'recommendation_probe', 200, body => recommendationMatches(body, user, 10));
    required('GET', '/api/v2/medicines?limit=20', token, null, 'catalog_probe', 200, catalogMatches);
    if (previous) {
      required('GET', `/api/v2/cabinets/${previous.cabinet_id}/items?limit=20`, token, null,
        'ownership_probe', 404, body => Boolean(body && body.code === 'CABINET_NOT_FOUND'));
    }
    previous = user;
    users.push(user);
    if (count >= 100 && vu % 100 === 0) console.log(`Preparation: ${vu}/${count} users`);
  }
  return { version: 1, date: day, users, expected_errors: {
    missing_token: { status: 401, code: 'UNAUTHORIZED' },
    negative_quantity: { status: 400, code: 'INVALID_INPUT' },
  } };
}

export default function () {}

export function handleSummary(data) {
  if (!data.setup_data || data.setup_data.users.length !== count) return {};
  return {
    '/results/users.json': JSON.stringify(data.setup_data, null, 2) + '\n',
    stdout: `Prepared ${count} isolated users; authentication, ownership and error contracts verified.\n`,
  };
}
