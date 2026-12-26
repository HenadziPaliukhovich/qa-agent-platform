// Requests to the task API. Every change carries the CSRF token of the session.
let csrfToken = null;
let onSessionLost = () => {};

export const session = { user: null };

export class ApiError extends Error {
  constructor(message, status, code) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export function setSession({ user, csrf_token: token }) {
  session.user = user;
  csrfToken = token;
}

export function whenSessionIsLost(callback) {
  onSessionLost = callback;
}

function describeError(body, status) {
  const detail = body?.detail ?? body;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail.map(item => `${(item.loc || []).at(-1)}: ${item.msg}`).join('; ');
  return detail?.error?.message || detail?.error || `The server answered with an error (HTTP ${status})`;
}

export async function api(path, method = 'GET', payload = undefined) {
  const headers = {};
  if (method !== 'GET' && csrfToken) headers['X-CSRF-Token'] = csrfToken;
  const isFile = payload instanceof FormData;
  if (payload !== undefined && !isFile) headers['Content-Type'] = 'application/json';
  let response;
  try {
    response = await fetch(path, { method, headers, body: payload === undefined || isFile ? payload : JSON.stringify(payload) });
  } catch {
    throw new ApiError('No connection to the server. Check the network and try again.', 0);
  }
  if (response.ok) {
    return response.headers.get('content-type')?.includes('json') ? response.json() : response.text();
  }
  const body = await response.json().catch(() => null);
  const code = body?.detail?.error?.code;
  if (code === 'login_required' || code === 'password_change_required') onSessionLost();
  throw new ApiError(describeError(body, response.status), response.status, code);
}

export function uploadFile(path, file) {
  const form = new FormData();
  form.append('file', file);
  return api(path, 'POST', form);
}
