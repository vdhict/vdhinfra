// upstream-health: flag every image and chart in the repo whose upstream is archived, moved, deprecated or
// unmaintained (tsk-2026-12-21-120, AGR-029: outdated is a defect). No dependencies, node 22+.
//
// Usage:
//   node upstream-health.mjs --repo <checkout> [--config <json>] [--max-age-months 12]
//   node upstream-health.mjs --refs <json> [--config <json>]       (test: {"images":[...],"charts":[...]})
// Env: GITHUB_TOKEN (optional, lifts the GitHub rate limit; never printed).
//
// Signals, per reference:
//   archived     the GitHub source repo has archived=true
//   moved        the GitHub source repo answers under another full_name (rename or transfer)
//   deprecated   Helm index says deprecated, or a Docker Hub description carries a deprecation notice
//   gone         the Docker Hub repository or the chart repository no longer answers (404)
//   stale        the newest sign of life (release, push, chart or image publish) is older than N months
//   hint         a curated registry-level notice from the config (a vendor announcement no API shows)
// Not counted (listed as info): slow = last release older than N months while the repo was pushed within 3 months.
// Output: one JSON line {"upstream_health_flag_count":N,...} for the Loki ruler, then one readable line per flag.
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';

const args = process.argv.slice(2);
const opt = (n, d = null) => { const i = args.indexOf(`--${n}`); return i >= 0 ? args[i + 1] : d; };
const MONTHS = Number(opt('max-age-months', '12'));
const NOW = Date.now();
const AGE_MS = MONTHS * 30.44 * 864e5;
const TOKEN = process.env.GITHUB_TOKEN || '';
const cfg = opt('config') ? JSON.parse(readFileSync(opt('config'), 'utf8')) : { hints: [], accepted: [] };
const UA = { 'user-agent': 'vdhinfra-upstream-health' };

// ---------- collect references ----------
function walk(dir, out = []) {
  for (const f of readdirSync(dir)) {
    const p = join(dir, f);
    const s = statSync(p);
    if (s.isDirectory()) { if (f !== '.git' && f !== 'node_modules') walk(p, out); }
    else if (/\.ya?ml$/.test(f)) out.push(p);
  }
  return out;
}
const IMG = /^[a-z0-9][a-z0-9.-]*(:[0-9]+)?\/[A-Za-z0-9._\/-]+(:[A-Za-z0-9._-]+)?(@sha256:[a-f0-9]{64})?$/;

function collect(repo) {
  const images = new Set(); const charts = new Map(); const hrepos = new Map(); const hrs = [];
  for (const file of walk(repo)) {
    const txt = readFileSync(file, 'utf8');
    for (const doc of txt.split(/^---\s*$/m)) {
      const kind = (doc.match(/^kind:\s*(\S+)/m) || [])[1];
      const name = (doc.match(/^metadata:\s*\n(?:[ ]+.*\n)*?[ ]+name:\s*(?:&\w+\s+)?([^\s#]+)/m) || [])[1];
      for (const m of doc.matchAll(/^\s*(?:-\s+)?(?:image|repository):\s*["']?([^\s"'#]+)["']?\s*$/gm)) {
        const v = m[1];
        if (v.startsWith('http') || v.startsWith('oci://') || v.includes('$')) continue;
        if (IMG.test(v) && v.split('/')[0].includes('.')) images.add(v);
        else if (/^[a-z0-9._-]+\/[a-z0-9._-]+(:[\w.-]+)?(@sha256:[a-f0-9]{64})?$/.test(v)) images.add('docker.io/' + v);
      }
      if (kind === 'HelmRepository') {
        const url = (doc.match(/^\s+url:\s*["']?([^\s"']+)/m) || [])[1];
        const type = (doc.match(/^\s+type:\s*["']?(\w+)/m) || [])[1] || 'default';
        if (name && url) hrepos.set(name, { url: url.replace(/\/$/, ''), type });
      } else if (kind === 'OCIRepository') {
        const url = (doc.match(/^\s+url:\s*["']?(oci:\/\/[^\s"']+)/m) || [])[1];
        if (url) charts.set(url, { src: `OCIRepository ${name}`, url, type: 'oci', chart: null });
      } else if (kind === 'HelmRelease') {
        const chart = (doc.match(/^[ \t]+chart:[ \t]*["']?([^\s"'#]+)["']?[ \t]*$/m) || [])[1];
        const ref = (doc.match(/sourceRef:\s*\n\s+kind:\s*HelmRepository\s*\n\s+name:\s*(\S+)/m) || [])[1];
        const version = (doc.match(/^\s+version:\s*["']?([^\s"'#]+)/m) || [])[1];
        if (chart && ref) hrs.push({ chart, ref, version, name });
        else if (chart && chart.startsWith('oci://')) charts.set(chart, { src: `HelmRelease ${name}`, url: chart, type: 'oci', chart: null, version });
      }
    }
  }
  for (const h of hrs) {
    const r = hrepos.get(h.ref);
    if (!r) continue;
    if (r.type === 'oci' || r.url.startsWith('oci://')) {
      const url = `${r.url}/${h.chart}`;
      charts.set(url, { src: `HelmRelease ${h.name} via HelmRepository ${h.ref}`, url, type: 'oci', chart: h.chart, version: h.version });
    } else {
      charts.set(`${r.url}#${h.chart}`, { src: `HelmRelease ${h.name} via HelmRepository ${h.ref}`, url: r.url, type: 'https', chart: h.chart, version: h.version });
    }
  }
  return { images: [...images], charts: [...charts.values()] };
}

// ---------- network helpers ----------
async function jget(url, headers = {}, tries = 3) {
  for (let i = 0; i < tries; i++) {
    try {
      const r = await fetch(url, { headers: { ...UA, ...headers }, signal: AbortSignal.timeout(20000) });
      if ((r.status === 429 || r.status >= 500) && i < tries - 1) { await new Promise(s => setTimeout(s, 2000 * (i + 1))); continue; }
      return r;
    } catch (e) { if (i === tries - 1) return { ok: false, status: 0, err: String(e.message || e), json: async () => null, text: async () => '' }; }
  }
}
const ghHeaders = () => ({ accept: 'application/vnd.github+json', ...(TOKEN ? { authorization: `Bearer ${TOKEN}` } : {}) });

const regHost = h => (h === 'docker.io' ? 'registry-1.docker.io' : h);
const tokCache = new Map();
async function reg(host, path, accept = '') {
  const url = `https://${regHost(host)}/v2/${path}`;
  const h = accept ? { accept } : {};
  const key = `${host}`;
  let r = await jget(url, { ...h, ...(tokCache.get(host + ':' + path.split('/').slice(0, -2).join('/')) ? { authorization: tokCache.get(host + ':' + path.split('/').slice(0, -2).join('/')) } : {}) });
  if (r.status === 401) {
    const wa = r.headers.get('www-authenticate') || '';
    const realm = (wa.match(/realm="([^"]+)"/) || [])[1]; const service = (wa.match(/service="([^"]+)"/) || [])[1];
    const scope = (wa.match(/scope="([^"]+)"/) || [])[1];
    if (realm) {
      const t = await jget(`${realm}?${service ? 'service=' + encodeURIComponent(service) + '&' : ''}${scope ? 'scope=' + encodeURIComponent(scope) : ''}`);
      const j = t.ok ? await t.json() : null;
      const tok = j && (j.token || j.access_token);
      if (tok) r = await jget(url, { ...h, authorization: `Bearer ${tok}` });
    }
  }
  return r;
}
function parseImage(ref) {
  const m = ref.match(/^([^/]+)\/(.+?)(?::([A-Za-z0-9._-]+))?(?:@(sha256:[a-f0-9]{64}))?$/);
  if (!m) return null;
  let [, host, repo, tag, dig] = m;
  if (host === 'index.docker.io') host = 'docker.io';
  if (host === 'docker.io' && !repo.includes('/')) repo = `library/${repo}`;
  return { host, repo, tag: tag || 'latest', digest: dig || null };
}
const MT = 'application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json';
function ghFromUrl(u) {
  if (!u) return null;
  const m = String(u).match(/github\.com[/:]([^/\s]+)\/([^/\s#.]+(?:\.[^/\s#.]+)*?)(?:\.git)?(?:[/#?].*)?$/);
  return m ? `${m[1]}/${m[2]}` : null;
}
// OCI image/chart: source repo (label or annotation) and created date.
async function ociInfo(host, repo, tagOrDigest) {
  const r = await reg(host, `${repo}/manifests/${tagOrDigest}`, MT);
  if (!r.ok) return { status: r.status };
  const man = await r.json();
  let src = man?.annotations?.['org.opencontainers.image.source'] || null;
  let created = man?.annotations?.['org.opencontainers.image.created'] || null;
  let m2 = man;
  if (man?.manifests?.length) {
    const pick = man.manifests.find(x => x.platform?.os === 'linux' && x.platform?.architecture === 'amd64') || man.manifests.find(x => x.platform?.os !== 'unknown') || man.manifests[0];
    const r2 = await reg(host, `${repo}/manifests/${pick.digest}`, MT);
    if (r2.ok) m2 = await r2.json();
    src = src || m2?.annotations?.['org.opencontainers.image.source'] || null;
    created = created || m2?.annotations?.['org.opencontainers.image.created'] || null;
  }
  src = src || m2?.annotations?.['org.opencontainers.image.source'] || null;
  if ((!src || !created) && m2?.config?.digest) {
    const rb = await reg(host, `${repo}/blobs/${m2.config.digest}`);
    if (rb.ok) {
      const cj = await rb.json().catch(() => null);
      src = src || cj?.config?.Labels?.['org.opencontainers.image.source'] || null;
      created = created || cj?.created || null;
    }
  }
  return { status: 200, src: ghFromUrl(src), created };
}

const ghCache = new Map();
async function ghRepo(slug) {
  const k = slug.toLowerCase();
  if (ghCache.has(k)) return ghCache.get(k);
  const p = (async () => {
    const r = await jget(`https://api.github.com/repos/${slug}`, ghHeaders());
    if (r.status === 404) return { missing: true };
    if (!r.ok) { info.push({ ref: slug, kind: 'error', why: `GitHub API answered ${r.status}${r.status === 403 || r.status === 429 ? ' (rate limit? set GITHUB_TOKEN)' : ''}` }); return { error: r.status }; }
    const j = await r.json();
    const rel = await jget(`https://api.github.com/repos/${j.full_name}/releases/latest`, ghHeaders());
    const rj = rel.ok ? await rel.json() : null;
    return {
      full: j.full_name, archived: !!j.archived, disabled: !!j.disabled,
      pushed: j.pushed_at ? Date.parse(j.pushed_at) : null,
      release: rj?.published_at ? Date.parse(rj.published_at) : null,
      moved: j.full_name.toLowerCase() !== k,
    };
  })();
  ghCache.set(k, p);
  return p;
}

// ---------- evaluation ----------
const flags = []; const info = []; let checked = 0;
const add = (ref, kind, why) => flags.push({ ref, kind, why });
const ago = t => `${Math.floor((NOW - t) / (30.44 * 864e5))} months ago`;
const iso = t => new Date(t).toISOString().slice(0, 10);

function judgeGh(ref, slug, g, extraDates = []) {
  if (!g || g.error) return;
  if (g.missing) { info.push({ ref, kind: 'source-not-visible', why: `source repo ${slug} is private or deleted` }); return; }
  if (g.archived) add(ref, 'archived', `${g.full} is archived on GitHub`);
  if (g.moved) add(ref, 'moved', `source ${slug} now lives at ${g.full}`);
  const dates = [g.pushed, g.release, ...extraDates].filter(Boolean);
  const newest = Math.max(0, ...dates);
  if (newest && NOW - newest > AGE_MS && !g.archived) add(ref, 'stale', `no release or push since ${iso(newest)} (${ago(newest)}), source ${g.full}`);
  else if (g.release && NOW - g.release > AGE_MS && g.pushed && NOW - g.pushed < 90 * 864e5) info.push({ ref, kind: 'slow', why: `last release ${iso(g.release)}, repo pushed ${iso(g.pushed)}` });
}
function hints(ref) {
  for (const h of cfg.hints || []) if (new RegExp(h.match).test(ref)) add(ref, 'hint', h.note);
}

// Newest publish of the package itself: highest version tag (and latest), by image created date. A label that points
// at the packaged software (postgres/postgres) says nothing about whether the packager still builds.
async function newestPublish(host, repo) {
  const tl = await reg(host, `${repo}/tags/list?n=1000`);
  if (!tl.ok) return null;
  const tags = ((await tl.json())?.tags || []);
  if (tags.length >= 1000) return null; // list is cut off (lexicographic first page): the newest tags are not in it
  const num = tags.map(t => [t, t.replace(/^v/, '').match(/^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?$/)]).filter(x => x[1])
    .map(([t, m]) => [t, [m[1], m[2] || 0, m[3] || 0, m[4] || 0].map(Number)]).filter(x => x[1][0] < 1900).sort((a, b) => { for (let i = 0; i < 4; i++) if (a[1][i] !== b[1][i]) return a[1][i] - b[1][i]; return 0; });
  const pick = new Set(num.slice(-2).map(x => x[0]));
  if (tags.includes('latest')) pick.add('latest');
  let newest = null;
  for (const t of pick) { const o = await ociInfo(host, repo, t); if (o.created) newest = Math.max(newest || 0, Date.parse(o.created)); }
  return newest;
}

async function checkImage(full) {
  const ref = full.replace(/@sha256:[a-f0-9]{64}$/, '');
  checked++;
  hints(ref);
  const p = parseImage(full); if (!p) return;
  const extra = [];
  let slug = null;
  if (p.host === 'docker.io') {
    const [ns, ...rest] = p.repo.split('/');
    const r = await jget(`https://hub.docker.com/v2/repositories/${ns}/${rest.join('/')}`);
    if (r.status === 404) add(ref, 'gone', `Docker Hub repository ${p.repo} does not exist`);
    else if (r.ok) {
      const j = await r.json();
      if (j.last_updated) extra.push(Date.parse(j.last_updated));
      const txt = `${j.description || ''}\n${(j.full_description || '').slice(0, 1500)}`;
      if (/(this (image|repository|project) (is|has been|was) (now )?(deprecated|archived|discontinued)|(is|are) no longer (maintained|updated|published)|has (been )?moved to|repository (is )?(deprecated|archived))/i.test(txt)) add(ref, 'deprecated', 'Docker Hub description carries a deprecation or move notice');
    }
  }
  const o = await ociInfo(p.host, p.repo, p.digest || p.tag);
  if (o.created) extra.push(Date.parse(o.created));
  slug = o.src;
  if (!slug && p.host === 'ghcr.io') { const [ow, ...rest] = p.repo.split('/'); slug = `${ow}/${rest[0]}`; }
  if (slug) {
    const g = await ghRepo(slug);
    // a ghcr guess that 404s is not a finding: the package name need not equal the repo name
    if (g?.missing && !o.src) {
      const np = await newestPublish(p.host, p.repo);
      if (np && NOW - np > AGE_MS) add(ref, 'stale', `no new image tag since ${iso(np)} (${ago(np)}), no source repository found`);
      else if (!np) info.push({ ref, kind: 'no-source', why: 'no source repository found' });
      return;
    }
    const before = flags.length;
    judgeGh(ref, slug, g, p.host === 'docker.io' ? extra : []);
    const regOwner = p.repo.split('/')[0].toLowerCase();
    if (flags.length === before && ['ghcr.io', 'quay.io'].includes(p.host) && slug.split('/')[0].toLowerCase() !== regOwner) {
      // the source looks alive: does the package itself still get new tags?
      const np = await newestPublish(p.host, p.repo);
      if (np && NOW - np > AGE_MS) add(ref, 'stale', `no new image tag since ${iso(np)} (${ago(np)}), the source repo ${slug} is active but this package is not built from it`);
    }
  } else if (p.host === 'docker.io' && extra.length) {
    const newest = Math.max(...extra);
    if (NOW - newest > AGE_MS) add(ref, 'stale', `Docker Hub last updated ${iso(newest)} (${ago(newest)}), no GitHub source found`);
  } else info.push({ ref, kind: 'no-source', why: 'no GitHub source label, checked registry only' });
}

function semverKey(t) {
  const m = t.replace(/^v/, '').match(/^(\d+)\.(\d+)\.(\d+)(-.*)?$/);
  return m ? [Number(m[1]), Number(m[2]), Number(m[3]), m[4] ? 0 : 1] : null;
}
const cmp = (a, b) => { for (let i = 0; i < 4; i++) if (a[i] !== b[i]) return a[i] - b[i]; return 0; };
const indexCache = new Map();

async function checkChart(c) {
  checked++;
  const ref = c.type === 'oci' ? c.url : `${c.url} (chart ${c.chart})`;
  hints(c.url);
  if (c.type === 'oci') {
    const m = c.url.match(/^oci:\/\/([^/]+)\/(.+)$/); if (!m) return;
    const [, host, repo] = m;
    const tl = await reg(host, `${repo}/tags/list?n=1000`);
    if (tl.status === 404) { add(ref, 'gone', 'OCI chart repository does not answer (404)'); return; }
    if (!tl.ok) return;
    const tags = ((await tl.json())?.tags || []).map(t => [t, semverKey(t)]).filter(x => x[1]).sort((a, b) => cmp(a[1], b[1]));
    if (!tags.length) return;
    const o = await ociInfo(host, repo, tags[tags.length - 1][0]);
    const created = o.created ? Date.parse(o.created) : null;
    let slug = o.src;
    if (slug) judgeGh(ref, slug, await ghRepo(slug), created ? [created] : []);
    else if (created && NOW - created > AGE_MS) add(ref, 'stale', `newest chart ${tags[tags.length - 1][0]} published ${iso(created)} (${ago(created)})`);
    return;
  }
  // https chart repository: index.yaml
  if (!indexCache.has(c.url)) indexCache.set(c.url, (async () => { const r = await jget(`${c.url}/index.yaml`); return r.ok ? await r.text() : { status: r.status }; })());
  const idx = await indexCache.get(c.url);
  if (typeof idx !== 'string') { add(ref, 'gone', `index.yaml answers ${idx.status}`); return; }
  const lines = idx.split('\n');
  const start = lines.findIndex(l => /^entries:/.test(l)); if (start < 0) return;
  let ind = null, cur = false, best = null, item = null;
  const items = [];
  for (let i = start + 1; i < lines.length; i++) {
    const l = lines[i];
    if (/^\S/.test(l)) break;
    const km = l.match(/^(\s+)([^\s:][^:]*):\s*$/);
    if (km && (ind === null || km[1].length === ind) && !/^\s*-/.test(l)) { if (ind === null) ind = km[1].length; cur = km[2].replace(/["']/g, '') === c.chart; item = null; continue; }
    if (!cur) continue;
    if (/^\s*- /.test(l) && (ind !== null) && (l.match(/^\s*/)[0].length <= ind + 2)) { item = { src: [] }; items.push(item); }
    if (!item) continue;
    const fm = l.match(/^\s+(?:- )?(created|version|deprecated):\s*"?([^"\s]+)"?\s*$/);
    if (fm && item[fm[1]] === undefined) item[fm[1]] = fm[2];
    const sm = l.match(/^\s+- (https?:\/\/github\.com\S+)\s*$/);
    if (sm) item.src.push(sm[1]);
  }
  if (!items.length) { add(ref, 'gone', `chart ${c.chart} not in index.yaml`); return; }
  for (const it of items) if (it.created && (!best || Date.parse(it.created) > Date.parse(best.created))) best = it;
  best = best || items[0];
  if (best.deprecated === 'true') add(ref, 'deprecated', `chart ${c.chart} is marked deprecated in the repository index`);
  const created = best.created ? Date.parse(best.created) : null;
  const slug = best.src.map(ghFromUrl).find(Boolean) || ghFromUrl(c.url);
  if (slug && /github/.test(c.url + best.src.join(' '))) {
    const g = await ghRepo(slug);
    judgeGh(ref, slug, g, created ? [created] : []);
  } else if (created && NOW - created > AGE_MS) add(ref, 'stale', `newest chart published ${iso(created)} (${ago(created)})`);
}

async function pool(items, n, fn) {
  const q = [...items];
  await Promise.all(Array.from({ length: n }, async () => { while (q.length) { const x = q.shift(); try { await fn(x); } catch (e) { info.push({ ref: String(x.url || x), kind: 'error', why: String(e.message || e) }); } } }));
}

if (args.includes('--list')) { const r = collect(opt('repo', '.')); console.log(JSON.stringify(r, null, 1)); process.exit(0); }
const refs = opt('refs') ? JSON.parse(readFileSync(opt('refs'), 'utf8')) : collect(opt('repo', '.'));
const seen = new Set();
const imgs = refs.images.filter(i => { const k = i.replace(/@sha256:[a-f0-9]{64}$/, ''); const bare = k.replace(/:[A-Za-z0-9._-]+$/, ''); if (seen.has(bare)) return false; seen.add(bare); return true; });
await pool(imgs, 6, checkImage);
await pool(refs.charts, 4, checkChart);

// accepted: known and carded, listed but not counted
const accepted = cfg.accepted || [];
const isAcc = f => accepted.find(a => f.ref.includes(a.match) && (!a.kind || a.kind === f.kind));
const counted = []; const quiet = [];
for (const f of flags) { const a = isAcc(f); (a ? quiet : counted).push(a ? { ...f, card: a.card, reason: a.reason } : f); }
// an accepted entry that matched nothing is stale itself: say so, so the list shrinks when the work is done
const unused = accepted.filter(a => !flags.some(f => f.ref.includes(a.match) && (!a.kind || a.kind === f.kind))).map(a => a.match);

counted.sort((a, b) => a.ref.localeCompare(b.ref));
const uniq = new Set(counted.map(f => f.ref)).size;
console.log(JSON.stringify({ upstream_health_flag_count: uniq, checked, accepted_count: quiet.length, flags: counted.map(f => `${f.ref} [${f.kind}] ${f.why}`.slice(0, 300)) }));
for (const f of counted) console.log(`FLAG ${f.kind.padEnd(10)} ${f.ref}: ${f.why}`);
for (const f of quiet) console.log(`ACCEPTED ${f.kind} ${f.ref} (${f.card}): ${f.why}`);
for (const u of unused) console.log(`ACCEPTED-UNUSED ${u} (matched nothing, remove it from the config)`);
for (const f of info) console.log(`INFO ${f.kind} ${f.ref}: ${f.why}`);
