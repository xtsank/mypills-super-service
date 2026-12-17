import http from 'k6/http';

const base = __ENV.BASE_URL || 'http://app:8080';

// Stable names prevent cabinet IDs from becoming metric labels.
export function request(method, path, token, payload, name, status, tags = {}) {
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = http.request(method, base + path, payload === null ? null : JSON.stringify(payload), {
    headers, tags: { name, ...tags }, timeout: '5s', redirects: 0,
    responseCallback: http.expectedStatuses(status),
  });
  let body = null;
  try { body = response.json(); } catch (_) { /* Count non-JSON as a contract failure. */ }
  return { response, body };
}

export const systemTags = ['status', 'method', 'name', 'scenario', 'check', 'expected_response', 'error_code'];
