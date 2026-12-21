// One sender for every Grype-pin alert to ntfy (pka-team), so night silence (AGR-074) and the token handling live in
// one place. Used only by the cluster-side forge-pin-status.ts: the workflow runs in a job that cannot reach ntfy and
// sends nothing (Argus: no alerts from jobs).
// CLI: node scripts/compliance/ntfy-alert.ts alert --title T --message M [--dry-run] [--now ISO]
// Env: ALERT_NTFY_TOKEN (bearer, by name; never in argv).
import { fileURLToPath } from 'node:url';

export const NTFY_SERVER = 'https://ntfy.bluejungle.net';
export const TOPIC = 'pka-team';

// 23:00-07:00 Europe/Amsterdam is silent (AGR-074). ntfy priority 3 (default) vibrates and sounds, so the night
// priority is 2 (low, no sound), never 3. By day an alert is priority 4.
export function amsterdamHour(now: Date): number {
  return Number(new Intl.DateTimeFormat('en-GB', { hour: '2-digit', hourCycle: 'h23', timeZone: 'Europe/Amsterdam' }).format(now));
}
export function alertPriority(now: Date): number {
  const h = amsterdamHour(now);
  return h >= 7 && h < 23 ? 4 : 2;
}
export function alertBody(title: string, message: string, now: Date): string {
  return JSON.stringify({ topic: TOPIC, title, message, priority: alertPriority(now), tags: ['warning'] });
}
export async function send(body: string, server = NTFY_SERVER, token = process.env.ALERT_NTFY_TOKEN): Promise<void> {
  if (!token) throw new Error('ALERT_NTFY_TOKEN is not set');
  const r = await fetch(`${server}/`, { method: 'POST', redirect: 'error', signal: AbortSignal.timeout(30_000), headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, body });
  if (!r.ok) throw new Error(`ntfy HTTP ${r.status}`);
}

const arg = (n: string) => { const i = process.argv.indexOf(n); return i >= 0 ? process.argv[i + 1] : undefined; };
if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  const now = arg('--now') ? new Date(arg('--now')!) : new Date();
  if (Number.isNaN(now.getTime())) { console.error('--now is not a date'); process.exit(2); }
  const mode = process.argv[2];
  const body = mode === 'alert' ? alertBody(arg('--title') ?? 'passkey-point: Grype pin', arg('--message') ?? '', now) : '';
  if (!body) { console.error('usage: ntfy-alert.ts alert'); process.exit(2); }
  if (process.argv.includes('--dry-run')) { console.log(body); process.exit(0); }
  try { await send(body); } catch (e) { console.error(`ntfy not sent: ${(e as Error).message}`); process.exit(1); }
}
