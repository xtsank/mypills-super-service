import test from 'node:test';
import assert from 'node:assert/strict';
import { credentials, sessionKind, injectedKind, pauseSeconds, stockMatches,
  recommendationMatches, catalogMatches, SAFE, UNSAFE } from '../model.js';

test('every VU gets its own login and the 50/30/20 mix with shifted starts', () => {
  const logins = new Set();
  for (let vu = 1; vu <= 512; vu++) {
    logins.add(credentials(vu).login);
    const kinds = Array.from({ length: 10 }, (_, i) => sessionKind(vu, i));
    assert.equal(kinds.filter(kind => kind === 'browse').length, 5);
    assert.equal(kinds.filter(kind => kind === 'recommend').length, 3);
    assert.equal(kinds.filter(kind => kind === 'write').length, 2);
  }
  assert.equal(logins.size, 512);
  assert.notEqual(sessionKind(1, 0), sessionKind(2, 0));
});

test('error schedule spans sessions and alternates both invalid operations', () => {
  for (const [percent, total] of [[0, 0], [10, 6], [20, 12]]) {
    const operations = Array.from({ length: 60 }, (_, index) => injectedKind(index + 1, percent));
    assert.equal(operations.filter(Boolean).length, total);
    assert.equal(operations.filter(value => value === 'missing_token').length, total / 2);
    assert.equal(operations.filter(value => value === 'negative_quantity').length, total / 2);
  }
  assert.equal(injectedKind(9, 10), null);
  assert.equal(injectedKind(10, 10), 'missing_token');
  assert.equal(injectedKind(20, 10), 'negative_quantity');
});

test('think time is reproducible, bounded and differs between users and steps', () => {
  const values = new Set();
  for (let vu = 1; vu <= 32; vu++) {
    for (let iteration = 0; iteration < 20; iteration++) {
      for (let step = 0; step < 5; step++) {
        const value = pauseSeconds(vu, iteration, step);
        assert(value >= 1 && value < 3);
        assert.equal(value, pauseSeconds(vu, iteration, step));
        values.add(value);
      }
    }
  }
  assert(values.size > 1000);
});

const user = { cabinet_id: 'owned-cabinet', safe_item_id: 'safe-item',
  unsafe_item_id: 'unsafe-item', manufactured: '2026-11-17' };
const stock = { total: 2, items: [
  { id: user.safe_item_id, medicine_id: SAFE, cabinet_id: user.cabinet_id,
    quantity: 4, minimum_quantity: 1, date_of_manufacture: user.manufactured },
  { id: user.unsafe_item_id, medicine_id: UNSAFE, cabinet_id: user.cabinet_id,
    quantity: 10, minimum_quantity: 1, date_of_manufacture: user.manufactured },
] };
const recommendation = { items: [{ medicine_id: SAFE, cabinet_id: user.cabinet_id,
  cabinet_item_id: user.safe_item_id, dosage: 1, unit_name: 'piece',
  frequency_per_day: 2, quantity_in_cabinet: 4 }] };

test('stock verification rejects wrong owner, lost writes and mutation of the unsafe item', () => {
  assert(stockMatches(stock, user, 4));
  assert(!stockMatches(stock, user, 6));
  assert(!stockMatches(stock, { ...user, cabinet_id: 'someone-else' }, 4));
  const corrupted = structuredClone(stock);
  corrupted.items[1].quantity = -1;
  assert(!stockMatches(corrupted, user, 4));
  assert(stockMatches(stock, user, null));
  corrupted.items[0].quantity = 0;
  assert(!stockMatches(corrupted, user, null));
});

test('recommendation verification rejects unsafe drugs, wrong dose, owner and stale quantity', () => {
  assert(recommendationMatches(recommendation, user, 4));
  for (const patch of [{ medicine_id: UNSAFE }, { dosage: 99 }, { cabinet_id: 'someone-else' },
    { quantity_in_cabinet: 10 }, { frequency_per_day: 0 }]) {
    assert(!recommendationMatches({ items: [{ ...recommendation.items[0], ...patch }] }, user, 4));
  }
  assert(!recommendationMatches({ items: [...recommendation.items, recommendation.items[0]] }, user, 4));
});

test('contract validators reject malformed JSON shapes and incomplete catalog', () => {
  for (const invalid of [null, {}, { items: null }, { items: [] }, { items: 'invalid' }]) {
    assert(!stockMatches(invalid, user, 4));
    assert(!recommendationMatches(invalid, user, 4));
    assert(!catalogMatches(invalid));
  }
  assert(catalogMatches({ total: 2, items: [
    { id: SAFE, effect_on_driver: false }, { id: UNSAFE, effect_on_driver: true },
  ] }));
  assert(!catalogMatches({ total: 2, items: [{ id: SAFE, effect_on_driver: false }] }));
});
