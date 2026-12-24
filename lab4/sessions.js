import { check, sleep } from 'k6';
import exec from 'k6/execution';
import { SharedArray } from 'k6/data';
import { Counter, Rate, Trend } from 'k6/metrics';
import { request } from './api.js';
import { credentials, sessionKind, injectedKind, pauseSeconds, stockMatches,
  recommendationMatches, catalogMatches, SAFE, ILLNESS } from './model.js';

export const users = new SharedArray('lab4 users', () => {
  const fixture = JSON.parse(open(__ENV.LAB4_USERS_FILE || '/results/users.json'));
  if (fixture.version !== 1 || !Array.isArray(fixture.users) || !fixture.users.length) {
    throw new Error('Prepare version 1 fixtures before running sessions');
  }
  return fixture.users;
});
const percent = Number(__ENV.LAB4_ERROR_PERCENT || 0);
const pauseScale = Number(__ENV.LAB4_PAUSE_SCALE || 1);
const seed = Number(__ENV.LAB4_SEED || 20261124);
if (![0, 10, 20].includes(percent)) throw new Error('LAB4_ERROR_PERCENT must be 0, 10 or 20');
if (!Number.isFinite(pauseScale) || pauseScale <= 0) throw new Error('Pause scale must be positive');
if (!Number.isInteger(seed) || seed < 0 || seed > 4294967295) throw new Error('Seed must be uint32');

const requests = new Counter('lab4_requests');
const business = new Counter('lab4_business_operations');
const injected = new Counter('lab4_injected_operations');
const unexpected = new Rate('lab4_unexpected_errors');
const correctErrors = new Rate('lab4_correct_action_errors');
const latency = new Trend('lab4_http_ms', true);
const started = new Counter('lab4_sessions_started');
const finished = new Counter('lab4_sessions_finished');
const durations = new Trend('lab4_session_ms', true);
const thinkTime = new Trend('lab4_pause_seconds');
const internalErrors = new Counter('lab4_script_errors');
class ContractFailure extends Error {}

// Each VU owns its state and account; neither counters nor tokens are shared.
let businessSequence = 0;
let quantity = null;

function tracked(method, path, token, payload, operation, status, validate, tags, isBusiness, intentional) {
  // JSON metadata is not a Prometheus label; retain the exact request boundary.
  exec.vu.metrics.metadata.request_started_unix = String(Date.now() / 1000);
  const result = request(method, path, token, payload, operation, status, {
    ...tags, operation, business: String(isBusiness), intentional: String(intentional),
  });
  let valid = false;
  try { valid = result.response.status === status && validate(result.body); } catch (_) { /* Invalid shape. */ }
  check(valid, { 'response matches contract': value => value }, { ...tags, operation });
  const outcome = valid ? (intentional ? 'expected_error' : 'success') : 'unexpected_error';
  const metricTags = { ...tags, operation, business: String(isBusiness), intentional: String(intentional), outcome };
  requests.add(1, metricTags);
  unexpected.add(!valid, metricTags);
  if (!intentional) correctErrors.add(!valid, metricTags);
  if (isBusiness) business.add(1, metricTags);
  if (intentional) injected.add(1, metricTags);
  latency.add(result.response.timings.duration, metricTags);
  delete exec.vu.metrics.metadata.request_started_unix;
  if (!valid) throw new ContractFailure(`${operation}: HTTP ${result.response.status}`);
  return result.body;
}

export function runSession(phase = 'measure') {
  const vu = exec.vu.idInTest;
  const iteration = exec.vu.iterationInInstance;
  const user = users[vu - 1];
  if (!user || user.vu !== vu) exec.test.abort('Not enough distinct prepared accounts for the VUs');
  const kind = sessionKind(vu, iteration);
  const currentTags = () => ({ phase: typeof phase === 'function' ? phase() : phase, kind });
  const tags = currentTags();
  const begin = Date.now();
  let step = 0;
  let completed = false;
  internalErrors.add(0, tags);
  finished.add(0, { ...tags, outcome: 'failed' });
  started.add(1, tags);

  function pause() {
    const seconds = pauseSeconds(vu, iteration, step++, seed) * pauseScale;
    thinkTime.add(seconds, currentTags());
    sleep(seconds);
  }

  let token;
  function action(method, path, payload, operation, validate, accept = () => {}) {
    businessSequence++;
    const phaseName = typeof phase === 'function' ? phase() : phase;
    const phasePercent = phaseName === 'steady-errors10' ? 10 : phaseName === 'steady-errors20' ? 20 : percent;
    const error = injectedKind(businessSequence, phasePercent);
    let body;
    if (error === 'missing_token') {
      body = tracked('GET', '/api/v2/users/me', null, null, error, 401,
        value => Boolean(value && value.code === 'UNAUTHORIZED'), currentTags(), true, true);
    } else if (error === 'negative_quantity') {
      body = tracked('PATCH', `/api/v2/cabinets/${user.cabinet_id}/items/${user.safe_item_id}`, token,
        { quantity: -1 }, error, 400, value => Boolean(value && value.code === 'INVALID_INPUT'), currentTags(), true, true);
    } else {
      body = tracked(method, path, token, payload, operation, 200, validate, currentTags(), true, false);
      accept(body);
    }
    pause();
    return { body, injected: error !== null };
  }

  function stock() {
    action('GET', `/api/v2/cabinets/${user.cabinet_id}/items?limit=20`, null,
      'list_items', body => stockMatches(body, user, quantity),
      body => { quantity = body.items.find(item => item.id === user.safe_item_id).quantity; });
  }

  try {
    const auth = tracked('POST', '/api/v2/sessions', null, credentials(vu), 'login', 200,
      body => Boolean(body && typeof body.token === 'string' && body.token.length &&
        body.user && body.user.id === user.user_id && body.user.login === user.login && body.user.is_driver === true),
      tags, false, false);
    token = auth.token;
    pause();
    if (kind === 'browse') {
      action('GET', '/api/v2/cabinets?limit=20', null, 'list_cabinets',
        body => Boolean(body && body.total === 1 && Array.isArray(body.items) &&
          body.items.length === 1 && body.items[0].id === user.cabinet_id));
      stock();
      action('GET', '/api/v2/medicines?limit=20', null, 'catalog', catalogMatches);
    } else if (kind === 'recommend') {
      stock();
      action('GET', '/api/v2/reference/illnesses?limit=20', null, 'illnesses',
        body => Boolean(body && Array.isArray(body.items) && body.items.some(item => item.id === ILLNESS)));
      action('GET', `/api/v2/recommendations?illness_id=${ILLNESS}&cabinet_id=${user.cabinet_id}`, null,
        'recommendation', body => recommendationMatches(body, user, quantity));
    } else {
      stock();
      const desired = ((quantity === null ? 10 : quantity) % 10) + 2;
      try {
        action('PATCH', `/api/v2/cabinets/${user.cabinet_id}/items/${user.safe_item_id}`,
          { quantity: desired }, 'update_quantity', body => Boolean(body && body.id === user.safe_item_id &&
            body.cabinet_id === user.cabinet_id && body.medicine_id === SAFE && body.quantity === desired),
          () => { quantity = desired; });
      } catch (error) {
        // A timed-out write may have committed. Reconcile on the next successful read.
        quantity = null;
        throw error;
      }
      stock();
    }
    completed = true;
  } catch (error) {
    if (!(error instanceof ContractFailure)) {
      internalErrors.add(1, tags);
      console.error('Unexpected script exception; inspect fixture/schema compatibility');
    }
  } finally {
    token = null;
    finished.add(1, { ...tags, outcome: completed ? 'completed' : 'failed' });
    durations.add(Date.now() - begin, { ...tags, outcome: completed ? 'completed' : 'failed' });
    // This pause is between sessions, outside the active-session interval.
    pause();
  }
}
