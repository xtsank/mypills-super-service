import assert from 'node:assert/strict';
import test from 'node:test';
import { correctDurationTrend } from '../fix-allure-duration-trend.mjs';

test('overlapping CI runs keep their own test durations after history merge', () => {
  const first = 'https://github.com/xtsank/mypills-super-service/actions/runs/13';
  const second = 'https://github.com/xtsank/mypills-super-service/actions/runs/14';
  const item = (reportUrl, start, duration) => ({ reportUrl, time: { start, stop: start + duration, duration } });
  const history = { a: { items: [item(second, 400, 70), item(first, 300, 30)] },
    b: { items: [item(second, 200, 20), item(first, 100, 50)] } };
  const runs = [{ reportUrl: second, data: { total: 2 } }, { reportUrl: first, data: { total: 2 } }];
  const durations = [{ reportUrl: second, data: { duration: 270 } }, { reportUrl: first, data: { duration: 230 } }];
  const { result } = correctDurationTrend(history, runs, durations);
  assert.deepEqual(result.map(point => point.data.duration), [90, 80]);
});

test('local history without CI URLs retains its existing correction behavior', () => {
  const history = { test: { items: [{ time: { start: 10, stop: 15, duration: 5 } }] } };
  const { result } = correctDurationTrend(history, [{ data: { total: 1 } }], [{ data: { duration: 5 } }]);
  assert.equal(result[0].data.duration, 5);
});
