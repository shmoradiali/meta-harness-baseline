// Talks to the local server. The access token arrives in the URL fragment (never sent to a
// server, never logged) and is handed back as a header on every request.

const STORE = 'mh-token';
const IN_ADDRESS = /^#t=([0-9a-f]{32,})$/;
let token = '';

// True while the address bar holds the printed address with its token (before initToken has taken it out).
export function tokenInAddress() {
  return IN_ADDRESS.test(location.hash);
}

export function initToken() {
  const match = location.hash.match(IN_ADDRESS);
  if (match) {
    token = match[1];
    try { localStorage.setItem(STORE, token); } catch (error) { /* private mode: keep it in memory */ }
    history.replaceState(null, '', location.pathname + '#/overview');
  } else {
    try { token = localStorage.getItem(STORE) || ''; } catch (error) { token = ''; }
  }
  return token;
}

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function request(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch (error) {
    throw new ApiError(0, 'The UI server is not answering. Is `python ui/web_ui.py` still running?');
  }
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null;
  }
  if (!response.ok) {
    throw new ApiError(response.status, (data && data.error) || `Request failed (${response.status}).`);
  }
  return data;
}

export function get(path, params) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params || {})) {
    if (value !== undefined && value !== null && value !== '') query.set(key, value);
  }
  const text = query.toString();
  return request(path + (text ? '?' + text : ''), { headers: { 'X-MH-Token': token } });
}

export function post(path, body) {
  return request(path, {
    method: 'POST',
    headers: { 'X-MH-Token': token, 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
}

// A file's bytes (a paper of the research library), with the token in the header like every other request.
export async function getBlob(path, params) {
  const query = new URLSearchParams(params || {}).toString();
  let response;
  try {
    response = await fetch(path + (query ? '?' + query : ''), { headers: { 'X-MH-Token': token } });
  } catch (error) {
    throw new ApiError(0, 'The UI server is not answering. Is `python ui/web_ui.py` still running?');
  }
  if (!response.ok) throw new ApiError(response.status, `Request failed (${response.status}).`);
  return response.blob();
}
