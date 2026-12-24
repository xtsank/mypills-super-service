import http from 'k6/http';
import { check, sleep } from 'k6';
import { Rate } from 'k6/metrics';

const failures = new Rate('lab8_price_errors');
const vus = Number(__ENV.LAB8_VUS || 64);
export const options = {
  scenarios: { fixed: { executor: 'ramping-vus', startVUs: vus, stages: [
    { duration: __ENV.LAB8_WARMUP || '30s', target: vus },
    { duration: __ENV.LAB8_DURATION || '600s', target: vus },
  ], gracefulRampDown: '30s' } },
  thresholds: { lab8_price_errors: ['rate<0.01'], 'http_req_duration{name:price}': ['p(95)<1000'] },
};
const base = 'http://app:8080';
function post(path, body, token) {
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;
  return http.post(base + path, JSON.stringify(body), { headers, tags: { name: 'setup' } });
}
export function setup() {
  const marker = `${Date.now()}-${Math.floor(Math.random()*1000000)}`;
  const user = post('/api/v2/users', {login:`lab8-${marker}`,email:`${marker}@example.test`,password:'StrongPassword123!',age:30,weight:70,is_driver:false,is_pregnant:false,allergies:[],illnesses:[]});
  if (user.status !== 201) throw new Error(`registration: ${user.status} ${user.body}`);
  const token = user.json('token');
  for (const id of ['00000000-0000-4000-8000-000000000042', '00000000-0000-4000-8000-000000000043']) {
    const response = post('/api/v2/restock-list', {medicine_id:id, desired_quantity:2}, token);
    if (response.status !== 201) throw new Error(`restock setup: ${response.status} ${response.body}`);
  }
  return { token };
}
export default function (data) {
  const response = http.get(base + '/api/v2/restock-list/price', {headers:{Authorization:`Bearer ${data.token}`},tags:{name:'price'},timeout:'5s'});
  let valid = false;
  try { const body=response.json(); valid=response.status===200 && body.store_id==='pharmacy-a' && body.total===361 && body.items.length===2; } catch (_) { /* Invalid responses fail the check. */ }
  check(valid, {'price response matches fixture': (ok) => ok});
  failures.add(!valid);
  sleep(1 + Math.random()*2);
}
