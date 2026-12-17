import exec from 'k6/execution';
import { Gauge } from 'k6/metrics';
import { runSession, users } from './sessions.js';
import { systemTags } from './api.js';

const plan = JSON.parse(open('/results/load-plan.json'));
if (plan.version !== 1 || plan.max_vus > users.length) throw new Error('Prepare all accounts in load-plan.json');
const origin = new Gauge('lab4_schedule_origin_seconds');
export const options = {
  scenarios: { load: { executor: 'ramping-vus', startVUs: plan.start_vus,
    stages: plan.phases.map(p => ({ duration: `${p.seconds}s`, target: p.target })),
    gracefulRampDown: `${plan.grace_seconds}s`, gracefulStop: `${plan.grace_seconds}s` } },
  systemTags,
  summaryTrendStats: ['min', 'avg', 'med', 'p(75)', 'p(90)', 'p(95)', 'p(99)', 'max'],
  // Saturation is a result of the experiment. Do not abort on HTTP failures or SLO.
  thresholds: { lab4_script_errors: ['count==0'] },
};

function phase() {
  const elapsed = (Date.now() - exec.scenario.startTime) / 1000;
  const current = plan.phases.find(p => elapsed >= p.start && elapsed < p.end);
  return current ? current.name : 'drain';
}

export default function () {
  if (exec.vu.iterationInInstance === 0) {
    origin.add(exec.scenario.startTime / 1000);
    if (exec.vu.idInTest === 1) console.log(`LAB4_ORIGIN=${exec.scenario.startTime / 1000}`);
  }
  runSession(phase);
}

export function handleSummary(data) {
  return { '/results/k6-summary.json': JSON.stringify(data, null, 2) + '\n',
    stdout: `LAB4_FINISHED: ${data.metrics.iterations ? data.metrics.iterations.values.count : 0} iterations\n` };
}
