const grantPrefix = '#distributed?grant=';
const sessionRef = 'tachyron.dashboard-session.v1';
const managedOrigin = 'http://127.0.0.1:8000';
const root = '/api/distributed/v1';
const hex = (bytes: Uint8Array) =>
  Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');

interface DashboardReply {
  readonly token?: unknown;
  readonly session?: unknown;
  readonly nonce?: unknown;
}

/** Send only same-origin, non-cacheable requests to the dashboard auth routes. */
async function post(
  path: string,
  headers: Record<string, string>,
): Promise<DashboardReply> {
  const response = await fetch(root + path, {
    method: 'POST',
    headers: { 'X-Tachyron-Request': '1', ...headers },
    cache: 'no-store',
    redirect: 'error',
    signal: AbortSignal.timeout(5000),
  });
  if (!response.ok) return {};
  const payload: unknown = await response.json();
  return payload && typeof payload === 'object' ? payload : {};
}

/** Use origin-scoped storage for a non-extractable CryptoKey, never an access token. */
function openKeyStore(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('tachyron-dashboard-keys', 1);
    request.onupgradeneeded = () => request.result.createObjectStore('session');
    request.onsuccess = () => resolve(request.result);
    request.onerror = () =>
      reject(new Error('Session key storage unavailable'));
  });
}

async function storeKey(identifier: string, key: CryptoKey): Promise<void> {
  const db = await openKeyStore();
  try {
    await new Promise<void>((resolve, reject) => {
      const transaction = db.transaction('session', 'readwrite');
      const store = transaction.objectStore('session');
      store.clear();
      store.put(key, identifier);
      transaction.oncomplete = () => resolve();
      transaction.onabort = () =>
        reject(new Error('Session key was not saved'));
    });
  } finally {
    db.close();
  }
  sessionStorage.setItem(sessionRef, identifier);
}

async function loadKey(identifier: string): Promise<CryptoKey | null> {
  const db = await openKeyStore();
  try {
    return await new Promise<CryptoKey | null>((resolve, reject) => {
      const request = db
        .transaction('session')
        .objectStore('session')
        .get(identifier);
      request.onsuccess = () => {
        const key: unknown = request.result;
        resolve(key instanceof CryptoKey && !key.extractable ? key : null);
      };
      request.onerror = () => reject(new Error('Session key was not read'));
    });
  } finally {
    db.close();
  }
}

function accessToken(reply: DashboardReply): string {
  return typeof reply.token === 'string' && /^[!-~]{32,128}$/.test(reply.token)
    ? reply.token
    : '';
}

async function exchangeGrant(grant: string): Promise<string> {
  const authorization = { Authorization: `Bearer ${grant}` };
  if (location.origin !== managedOrigin)
    return accessToken(await post('/dashboard-grant/redeem', authorization));
  if (!globalThis.crypto?.subtle) return '';

  const seed = crypto.getRandomValues(new Uint8Array(32));
  const key = await crypto.subtle.importKey(
    'raw',
    seed,
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  );
  const encoded = hex(seed);
  seed.fill(0);
  const reply = await post('/dashboard-grant/redeem', {
    ...authorization,
    'X-Tachyron-Session-Key': encoded,
  });
  const access = accessToken(reply);
  if (
    access &&
    typeof reply.session === 'string' &&
    /^[0-9a-f]{32}$/.test(reply.session)
  ) {
    try {
      await storeKey(reply.session, key);
    } catch {
      // The exchange still authorizes this page. Recovery uses the launcher.
    }
  }
  return access;
}

async function restoreSession(): Promise<string> {
  if (location.origin !== managedOrigin || !globalThis.crypto?.subtle)
    return '';
  const identifier = sessionStorage.getItem(sessionRef);
  if (!identifier || !/^[0-9a-f]{32}$/.test(identifier)) return '';
  const key = await loadKey(identifier);
  if (!key) return '';
  const headers = { 'X-Tachyron-Session': identifier };
  const { nonce } = await post('/dashboard-session/challenge', headers);
  if (typeof nonce !== 'string' || !/^[0-9a-f]{64}$/.test(nonce)) return '';
  const message = new TextEncoder().encode(
    `tachyron-dashboard-restore-v1:${identifier}:${nonce}`,
  );
  const proof = await crypto.subtle.sign('HMAC', key, message);
  return accessToken(
    await post('/dashboard-session/restore', {
      ...headers,
      'X-Tachyron-Session-Proof': hex(new Uint8Array(proof)),
    }),
  );
}

/** Hold the access credential in page memory. Restore only with proof of key possession. */
export async function redeemDashboardGrant(): Promise<string> {
  try {
    if (!location.hash.startsWith(grantPrefix)) return await restoreSession();
    const grant = location.hash.slice(grantPrefix.length);
    history.replaceState(history.state, '', '/#distributed');
    return /^[A-Za-z0-9_-]{43}$/.test(grant) ? await exchangeGrant(grant) : '';
  } catch {
    return '';
  }
}
