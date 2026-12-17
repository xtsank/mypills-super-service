// Pure workload rules, shared by preparation, sessions and contract tests.
export const SAFE = '00000000-0000-4000-8000-000000000042';
export const UNSAFE = '00000000-0000-4000-8000-000000000043';
export const ILLNESS = '00000000-0000-4000-8000-000000000041';
const cycle = ['browse', 'recommend', 'browse', 'write', 'browse',
  'recommend', 'browse', 'write', 'browse', 'recommend'];

export function credentials(vu) {
  const login = `lab4vu${String(vu).padStart(4, '0')}`;
  return { login, password: `Lab4_${login}_pass` };
}

export function sessionKind(vu, iteration) {
  return cycle[(vu - 1 + iteration) % cycle.length];
}

// The sequence starts at 1 and persists across sessions of a VU.
export function injectedKind(sequence, percent) {
  if (percent === 0) return null;
  const period = 100 / percent;
  if (sequence % period !== 0) return null;
  return (sequence / period) % 2 === 1 ? 'missing_token' : 'negative_quantity';
}

export function pauseSeconds(vu, iteration, step, seed = 20261124) {
  let value = (seed ^ Math.imul(vu, 2654435761) ^ Math.imul(iteration + 1, 2246822519) ^ step) >>> 0;
  value ^= value << 13;
  value ^= value >>> 17;
  value ^= value << 5;
  return 1 + (value >>> 0) / 4294967296 * 2;
}

export function stockMatches(body, user, expectedQuantity) {
  if (!body || body.total !== 2 || !Array.isArray(body.items) || body.items.length !== 2) return false;
  const safe = body.items.find(item => item.id === user.safe_item_id);
  const unsafe = body.items.find(item => item.id === user.unsafe_item_id);
  return Boolean(safe && unsafe && safe.medicine_id === SAFE && unsafe.medicine_id === UNSAFE &&
    body.items.every(item => item.cabinet_id === user.cabinet_id &&
      item.date_of_manufacture === user.manufactured && item.minimum_quantity === 1) &&
    unsafe.quantity === 10 && (expectedQuantity === null
      ? [2, 4, 6, 8, 10].includes(safe.quantity) : safe.quantity === expectedQuantity));
}

export function recommendationMatches(body, user, expectedQuantity) {
  if (!body || !Array.isArray(body.items) || body.items.length !== 1) return false;
  const item = body.items[0];
  return item.medicine_id === SAFE && item.cabinet_id === user.cabinet_id &&
    item.cabinet_item_id === user.safe_item_id && item.dosage === 1 &&
    item.unit_name === 'piece' && item.frequency_per_day === 2 &&
    (expectedQuantity === null ? [2, 4, 6, 8, 10].includes(item.quantity_in_cabinet)
      : item.quantity_in_cabinet === expectedQuantity);
}

export function catalogMatches(body) {
  return Boolean(body && body.total === 2 && Array.isArray(body.items) && body.items.length === 2 &&
    body.items.some(item => item.id === SAFE && item.effect_on_driver === false) &&
    body.items.some(item => item.id === UNSAFE && item.effect_on_driver === true));
}
