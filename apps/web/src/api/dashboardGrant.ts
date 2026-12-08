/**
 * Strip a launcher grant from this history entry before attempting redemption.
 * @returns The operator token for this page only, or an empty value on refusal.
 */
export async function redeemDashboardGrant(): Promise<string> {
  const prefix = '#distributed?grant=';
  if (!location.hash.startsWith(prefix)) return '';
  const grant = location.hash.slice(prefix.length);
  history.replaceState(history.state, '', '/#distributed');
  if (!/^[A-Za-z0-9_-]{43}$/.test(grant)) return '';

  try {
    const response = await fetch('/api/distributed/v1/dashboard-grant/redeem', {
      method: 'POST',
      headers: {
        'X-Tachyron-Request': '1',
        Authorization: `Bearer ${grant}`,
      },
      cache: 'no-store',
      redirect: 'error',
      signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) return '';
    const payload: unknown = await response.json();
    if (
      payload &&
      typeof payload === 'object' &&
      'token' in payload &&
      typeof payload.token === 'string' &&
      /^[!-~]{32,128}$/.test(payload.token)
    ) {
      return payload.token;
    }
  } catch {
    // A lost or failed exchange returns to the locked workspace.
  }
  return '';
}
