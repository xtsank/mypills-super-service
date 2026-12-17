import { runSession, users } from './sessions.js';
import { systemTags } from './api.js';

const vus = Number(__ENV.LAB4_SMOKE_VUS || 1);
const iterations = Number(__ENV.LAB4_SMOKE_ITERATIONS || 20);
const output = __ENV.LAB4_SMOKE_OUTPUT || '/results/smoke';
if (!Number.isInteger(vus) || vus < 1 || vus > users.length) throw new Error('Prepare enough accounts for smoke VUs');
if (!Number.isInteger(iterations) || iterations < 1 || iterations > 100) throw new Error('Smoke iterations must be 1..100');

export const options = {
  scenarios: { smoke: { executor: 'per-vu-iterations', vus, iterations, maxDuration: '30m' } },
  systemTags,
  summaryTrendStats: ['min', 'avg', 'med', 'p(75)', 'p(90)', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    checks: ['rate==1'],
    lab4_unexpected_errors: ['rate==0'],
    lab4_script_errors: ['count==0'],
    'lab4_sessions_finished{outcome:failed}': ['count==0'],
    iterations: [`count==${vus * iterations}`],
  },
};

export default function () { runSession('smoke'); }

export function handleSummary(data) {
  // No auth response or password is ever added to setup data or summary.
  return {
    [`${output}-summary.json`]: JSON.stringify(data, null, 2) + '\n',
    stdout: `Smoke finished: ${data.metrics.iterations ? data.metrics.iterations.values.count : 0} sessions; see ${output}-summary.json\n`,
  };
}
