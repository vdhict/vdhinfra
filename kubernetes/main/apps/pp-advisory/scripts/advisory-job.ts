// Cluster job around scripts/release/advisory-check.ts (INF-SC-09: critical advisories handled within 72 hours).
//
//   node advisory-job.ts --dir <wire dir>
//
// What it adds to the check: it runs it, turns the result into an ntfy alert on pka-team (the check itself sends
// nothing), and writes state/last-run.json so a first real run leaves evidence. Alerts: a failed check (exit 2), and
// every day any blocking finding is open (exit 10), with the hours left; OVERDUE in the title past 72 h. No alert on
// a clean run. Quiet hours (23:00-07:00, AGR-074) are handled by the sender (scripts/compliance/ntfy-alert.ts).
//
// Exit codes of this job (what Kubernetes sees): 0 the check ran and any alert it needed was delivered; 2 the check
// itself failed (alert attempted); 1 the check ran but the alert could not be delivered. An open advisory is NOT a
// failed job: the alert is the signal, so `kube_cronjob_status_last_successful_time` stays a clean "it is still
// running" measure for the stoppage alert (deploy/cluster/advisory-check-alert.yaml).
// Without ALERT_NTFY_TOKEN (the secret is optional until U1 exists) the sender throws, so an open advisory ends in exit 1:
// the job is Failed and the PrometheusRule on the job status alerts through Alertmanager. With a token ntfy is the extra path.
// The ntfy token is read from the environment by the sender and is removed from the environment of the check.
import { spawnSync } from 'node:child_process';
import { mkdirSync, realpathSync, renameSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { alertBody, send } from '../compliance/ntfy-alert.ts';

export interface Summary {
  at?: string; release?: string; sboms?: number; findings?: number; open?: number; new?: string[]; overdue?: string[];
  dueIn24h?: string[]; resolved?: string[]; firstDeadline?: string | null; base?: { movedSince?: string | null }; error?: string;
}
export interface Alert { title: string; message: string }

/** The last line of the check's stdout that is a JSON object, or null. */
export function lastJson(stdout: string): Summary | null {
  for (const line of stdout.split('\n').reverse()) {
    if (!line.startsWith('{')) continue;
    try { const v = JSON.parse(line); if (v && typeof v === 'object') return v as Summary; } catch { /* keep looking */ }
  }
  return null;
}

/** Pure: the alert for one run, or null when nothing needs saying. `code` is the check's exit status (null: killed). */
export function planAlert(code: number | null, s: Summary | null, now: Date): Alert | null {
  const failed = code === 2 || (code !== 0 && code !== 10) || !s || (code === 10 && !s.open) || (code === 0 && s.open === undefined);
  if (failed) {
    const why = s?.error ? `: ${String(s.error).slice(0, 300)}` : code === null ? ': killed or timed out' : `: exit ${code}, no summary`;
    return { title: 'passkey-point: advisory check FAILED', message: `The scheduled advisory check did not complete${why}. No scan result for this run, the 72 h clock keeps running (INF-SC-09).` };
  }
  if (code === 0) return null;
  const overdue = s.overdue ?? [];
  const hoursLeft = s.firstDeadline ? Math.floor((Date.parse(s.firstDeadline) - now.getTime()) / 3_600_000) : null;
  const parts = [`${s.open} open blocking finding(s)`];
  if (overdue.length) parts.push(`OVERDUE: ${overdue.join(', ')}`);
  else if (hoursLeft !== null) parts.push(`first deadline in ${hoursLeft} h (${s.firstDeadline})`);
  if (s.new?.length) parts.push(`new: ${s.new.join(', ')}`);
  if (s.dueIn24h?.length) parts.push(`due within 24 h: ${s.dueIn24h.join(', ')}`);
  if (s.base?.movedSince) parts.push(`upstream base moved since ${s.base.movedSince}: rebuild`);
  parts.push('Runbook: docs/runbooks/advisory-72h.md');
  return { title: `passkey-point: advisory ${overdue.length ? 'OVERDUE' : 'open'} (${s.open})`, message: parts.join('. ') };
}

export interface Deps {
  now: () => Date;
  check: (dir: string) => { status: number | null; stdout: string };
  notify: (body: string) => Promise<void>;
  write: (path: string, text: string) => void;
}

export async function runJob(dir: string, d: Deps): Promise<number> {
  const now = d.now();
  const r = d.check(dir);
  const s = lastJson(r.stdout);
  const alert = planAlert(r.status, s, now);
  let delivered = true;
  if (alert) {
    try { await d.notify(alertBody(alert.title, alert.message, now)); } catch (e) { delivered = false; console.error(`ntfy not sent: ${(e as Error).message}`); }
  }
  const exit = alert?.title.includes('FAILED') ? 2 : delivered ? 0 : 1;
  d.write(join(dir, 'state', 'last-run.json'), JSON.stringify({ at: now.toISOString(), checkExit: r.status, jobExit: exit, alerted: !!alert, alertDelivered: alert ? delivered : null, open: s?.open ?? null, release: s?.release ?? null }) + '\n');
  console.log(JSON.stringify({ at: now.toISOString(), checkExit: r.status, jobExit: exit, alerted: !!alert, delivered, summary: s }));
  return exit;
}

const here = dirname(fileURLToPath(import.meta.url));
export const realDeps: Deps = {
  now: () => new Date(),
  check: (dir) => {
    const env = { ...process.env }; delete env.ALERT_NTFY_TOKEN;
    const r = spawnSync(process.execPath, [join(here, 'advisory-check.ts'), '--dir', dir], { encoding: 'utf8', env, timeout: 780_000, maxBuffer: 1 << 26 });
    if (r.stderr) process.stderr.write(r.stderr.slice(-2000));
    return { status: r.status, stdout: r.stdout ?? '' };
  },
  notify: (body) => send(body),
  write: (path, text) => { mkdirSync(dirname(path), { recursive: true }); writeFileSync(`${path}.tmp`, text); renameSync(`${path}.tmp`, path); },
};

// realpath on both sides: a ConfigMap volume projects files as symlinks, so argv[1] is not the module's own path and a
// plain comparison would skip main and let the pod exit 0 without a scan (Codex review 2026-12-02).
if (process.argv[1] && realpathSync(fileURLToPath(import.meta.url)) === realpathSync(process.argv[1])) {
  const i = process.argv.indexOf('--dir');
  const dir = i >= 0 ? process.argv[i + 1] : undefined;
  if (!dir) { console.error('usage: advisory-job.ts --dir <wire dir>'); process.exit(2); }
  runJob(dir, realDeps).then((c) => process.exit(c), (e) => { console.error(String(e?.message ?? e)); process.exit(2); });
}
