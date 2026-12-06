// chg-2026-11-18-001 (tsk-2026-11-14-151 job 1, option B; Larry 18-11 070218, team choice): a throwaway Entra app
// "atlas-devtenant-intune-pilot" that holds ONLY the seven Graph application permissions the iOS pilot needs. It is
// created and granted by atlas-devtenant-build (which keeps its own 24 roles, unchanged) and removed after the pilot.
// Execute create/cleanup only after Argus' verdict on precisely this script (wo 18-11 review after 17:00).
//
// Runs INSIDE the devtenant image (passkey-point-devtenant a79ede4f) as a devtenant-build Job. The build sign-in is the
// image's own appSignIn (tenant pin + self-check). The pilot key pair is made IN THE POD with openssl (as the image's
// makeCert does), never on the Mini; the certificate ends no later than PILOT_DEADLINE. Key route (a): the pod writes it
// once as Secret devtenant-build/atlas-devtenant-pilot-key with a one-time ServiceAccount whose Role can only create
// secrets (hack/ops/chg-2026-11-18-001-pilot-keywriter-rbac.yaml); Atlas removes that Role right after create.
// Tokens and the private key stay in memory and are never printed; only thumbprints and ids are.
//
//   node /work/pilot-app.mjs dry                          GETs only (+ an in-memory openssl probe, key discarded)
//   node /work/pilot-app.mjs create  --expect <sha>       Secret, app, SP, seven grants, read-back, pilot sign-in test
//   node /work/pilot-app.mjs cleanup --expect <appId>     delete app + SP (also from deleted items), read back 404
//   node /work/pilot-app.mjs readback --expect <appId>    GETs only: C3 readback (one cert credential, no secret, no owner)
//
// Revision 2 (19-11, after create attempts 1+2): Graph replication lag gave a 404 on the first grant right after the SP
// was created, and the undo/cleanup trusted a lagging 404 (F-2/F-3). Now: SP and grant POSTs retry on 400/404 only;
// purge() deletes by object id and needs a real 204 on deletedItems plus three spaced 404 reads; cleanup also purges a
// pilot app that is only left in deletedItems; F-2 exit 6 once anything was written; F-4 keyCredential endDateTime
// read back in create; F-6 aud + idtyp required; A3 fetch errors carry err.cause.code. Argus R1: cleanup with no target
// is never ok; R2: owners none or exactly the build SP.
//
// Pilot jobs sign in with pilotSignIn() (exported): the pilot token must carry exactly the seven roles, tid/appid
// pinned, app-only, wids per F1; F2/F3 (no directory role, no group, oid is the pilot SP) are read with the BUILD token,
// because the pilot app has no RoleManagement read. After PILOT_DEADLINE it refuses.
//
// Exit: 0 ok | 2 refused before any write | 5 failed, this run's writes undone (except the Secret, see RESULT) |
// 6 failed AND undo not verified, or an unexpected error after the first write (F-2). Every result line is one JSON object prefixed "RESULT ".
import { createHash, X509Certificate } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';

export const TENANT_ID = '95cf7dac-b898-4b02-a22a-1379e2fde497';
export const INITIAL_DOMAIN = '7m5b27gbc.onmicrosoft.com';
export const BUILD_APP_ID = '9d98adaf-499f-49b2-ba94-cab1a5e42514';
export const BUILD_NAME = 'atlas-devtenant-build';
export const BUILD_ROLE_COUNT = 24;            // measured 2026-11-18T04:22Z (01-dry); must not change
export const PILOT_NAME = 'atlas-devtenant-intune-pilot';
export const PILOT_DEADLINE = new Date('2026-11-20T22:59:00Z');   // vr 20-11 23:59 Europe/Amsterdam
export const NAMESPACE = 'devtenant-build';
export const KEY_SECRET = 'atlas-devtenant-pilot-key';
export const GRAPH_APP_ID = '00000003-0000-0000-c000-000000000000';
export const SEVEN = Object.freeze(['Device.Read.All', 'DeviceManagementServiceConfig.Read.All',
  'DeviceManagementConfiguration.Read.All', 'DeviceManagementManagedDevices.Read.All',
  'DeviceManagementServiceConfig.ReadWrite.All', 'DeviceManagementConfiguration.ReadWrite.All',
  'DeviceManagementApps.ReadWrite.All']);
export const BUILD_NEEDS = Object.freeze(['Application.ReadWrite.All', 'AppRoleAssignment.ReadWrite.All']);
export const APP_ONLY_DEFAULT_WIDS = '0997a1d0-0d1d-4acb-b408-d5ca73121e90';
const G = 'https://graph.microsoft.com/v1.0';
const K8S = 'https://kubernetes.default.svc';
const SA_DIR = '/var/run/secrets/kubernetes.io/serviceaccount';
const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export const sha = (v) => createHash('sha256').update(JSON.stringify(v)).digest('hex');
const out = (o) => console.log('RESULT ' + JSON.stringify(o));
let wrote = false;                                  // F-2: once true, an unexpected error exits 6, never 2
const markWrote = () => { wrote = true; };
export class Refused extends Error {}
const sorted = (a) => [...a].sort();
export const sameSet = (a, b) => a.length === b.length && new Set(a).size === a.length && sorted(a).every((x, i) => x === sorted(b)[i]);
export const stateOf = (as) => as.map((a) => ({ id: String(a.id), resourceId: String(a.resourceId), appRoleId: String(a.appRoleId) }))
  .sort((x, y) => (x.id < y.id ? -1 : x.id > y.id ? 1 : 0));

/** Whole days from now that keep the certificate's end at or before the deadline; refuses below one day. */
export function certDays(now, deadline = PILOT_DEADLINE) {
  const d = Math.floor((deadline.getTime() - now.getTime()) / 86400000);
  if (d < 1) throw new Refused(`less than one day before the pilot deadline ${deadline.toISOString()}: no new key`);
  return d;
}

/** The seven Graph application role ids, exactly one each, or a refusal. */
export function sevenRoleIds(graphSp) {
  if (String(graphSp.appId).toLowerCase() !== GRAPH_APP_ID) throw new Refused('the Graph SP is not Microsoft Graph');
  const ids = {};
  for (const v of SEVEN) {
    const m = (graphSp.appRoles ?? []).filter((r) => r.value === v && (r.allowedMemberTypes ?? []).includes('Application'));
    if (m.length !== 1) throw new Refused(`Graph has ${m.length} application roles named ${v}, need exactly 1`);
    ids[v] = String(m[0].id);
  }
  return ids;
}

/** Pure: everything create depends on, and the sha the dry run prints for --expect. */
export function planCreate(buildSp, graphSp, buildAssignments, pilotApps, pilotSps) {
  if (String(buildSp.appId).toLowerCase() !== BUILD_APP_ID || buildSp.displayName !== BUILD_NAME) throw new Refused('build SP identity mismatch');
  const roleId = sevenRoleIds(graphSp);
  if (pilotApps.length || pilotSps.length) throw new Refused(`${pilotApps.length} app(s) and ${pilotSps.length} SP(s) named ${PILOT_NAME} exist already: clean up first`);
  const name = (id) => (graphSp.appRoles ?? []).find((r) => String(r.id) === String(id))?.value ?? null;
  const graphRoles = buildAssignments.filter((a) => String(a.resourceId) === String(graphSp.id)).map((a) => name(a.appRoleId));
  if (buildAssignments.length !== BUILD_ROLE_COUNT) throw new Refused(`build SP holds ${buildAssignments.length} assignments, expected ${BUILD_ROLE_COUNT}`);
  for (const r of BUILD_NEEDS) if (!graphRoles.includes(r)) throw new Refused(`build SP lacks ${r}`);
  const buildState = stateOf(buildAssignments);
  const basis = { buildSpId: String(buildSp.id), graphSpId: String(graphSp.id), roleId, buildStateSha256: sha(buildState) };
  return { ...basis, planSha256: sha(basis) };
}

/** Pure: the pilot SP's assignments are exactly the seven on Graph, nothing else. */
export function pilotGrantsOk(graphSp, pilotSpId, assignments) {
  const name = (id) => (graphSp.appRoles ?? []).find((r) => String(r.id) === String(id))?.value ?? null;
  return assignments.every((a) => String(a.principalId) === String(pilotSpId) && String(a.resourceId) === String(graphSp.id))
    && sameSet(assignments.map((a) => name(a.appRoleId)), [...SEVEN]);
}

/** Pure: token-stage checks for a pilot token (no Graph call). */
export function checkPilotClaims(claims, pilotAppId) {
  const has = (k) => Object.prototype.hasOwnProperty.call(claims, k);
  if (String(claims.tid ?? '').toLowerCase() !== TENANT_ID) throw new Refused(`pilot token tid ${claims.tid} is not the dev tenant`);
  if (String(claims.appid ?? claims.azp ?? '').toLowerCase() !== String(pilotAppId).toLowerCase()) throw new Refused('pilot token is for another app');
  if (claims.idtyp !== 'app') throw new Refused('pilot token is not app-only (idtyp must be app)');
  if (!['https://graph.microsoft.com', GRAPH_APP_ID].includes(String(claims.aud ?? ''))) throw new Refused('pilot token aud is not Microsoft Graph');
  if (has('scp')) throw new Refused('pilot token carries scp');
  if (has('wids')) {
    const w = claims.wids;
    if (!Array.isArray(w) || w.length > 1 || (w.length === 1 && String(w[0]).toLowerCase() !== APP_ONLY_DEFAULT_WIDS)) throw new Refused(`pilot token wids ${JSON.stringify(w)} not acceptable (F1)`);
  }
  const roles = Array.isArray(claims.roles) ? claims.roles.map(String) : [];
  if (!sameSet(roles, [...SEVEN])) throw new Refused(`pilot token roles differ from the seven (extra ${roles.filter((r) => !SEVEN.includes(r)).length}, missing ${SEVEN.filter((r) => !roles.includes(r)).length})`);
  if (!GUID.test(String(claims.oid ?? ''))) throw new Refused('pilot token oid is not a GUID');
  return String(claims.oid);
}

const decode = (tok) => { try { return JSON.parse(Buffer.from(String(tok).split('.')[1] ?? '', 'base64url').toString('utf8')); } catch { return null; } };

/**
 * Pilot sign-in for the pilot jobs. io: { fetch, clientAssertion } from the image (lib/app-auth.ts clientAssertion).
 * buildGet(path) reads Graph with the BUILD session token. Returns { token, oid, roles } or throws Refused.
 */
export async function pilotSignIn({ fetchFn, clientAssertion, buildGet, pilotAppId, key, now }) {
  if (now.getTime() >= PILOT_DEADLINE.getTime()) throw new Refused(`after the pilot deadline ${PILOT_DEADLINE.toISOString()}: the pilot app is not used any more`);
  if (!GUID.test(String(pilotAppId))) throw new Refused('pilot app id is not a GUID');
  const r = await fetchFn(`https://login.microsoftonline.com/${TENANT_ID}/oauth2/v2.0/token`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ grant_type: 'client_credentials', client_id: pilotAppId, scope: 'https://graph.microsoft.com/.default',
      client_assertion_type: 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer', client_assertion: clientAssertion(pilotAppId, key, now) }).toString() });
  let j = null; try { j = JSON.parse(await r.text()); } catch { j = null; }
  if (r.status !== 200 || typeof j?.access_token !== 'string') throw new Refused(`pilot token refused (${r.status} ${String(j?.error ?? '')})`);
  const claims = decode(j.access_token);
  if (!claims || typeof claims !== 'object') throw new Refused('pilot token payload unreadable');
  const oid = checkPilotClaims(claims, pilotAppId);
  // F3/F2 with the build token.
  const sp = await buildGet(`/servicePrincipals(appId='${pilotAppId}')?$select=id,appId,displayName`);
  if (sp.status !== 200 || String(sp.json?.id) !== oid || sp.json?.displayName !== PILOT_NAME) throw new Refused('F3: token oid is not the pilot SP');
  const ra = await buildGet(`/roleManagement/directory/roleAssignments?$filter=principalId eq '${oid}'`);
  if (ra.status !== 200 || !Array.isArray(ra.json?.value) || ra.json.value.length || ra.json['@odata.nextLink']) throw new Refused('F2: pilot SP holds a directory role (or the read failed)');
  const tm = await buildGet(`/servicePrincipals/${oid}/transitiveMemberOf`);
  if (tm.status !== 200 || !Array.isArray(tm.json?.value) || tm.json.value.length || tm.json['@odata.nextLink']) throw new Refused('F2: pilot SP is in a group (or the read failed)');
  return { token: j.access_token, oid, roles: sorted(claims.roles) };
}

/** Key pair in memory via openssl (as the image's makeCert): nothing on disk. */
export function makeCert(cn, days) {
  const pem = execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:3072', '-nodes', '-sha256', '-days', String(days), '-subj', `/CN=${cn}`, '-keyout', '-'], { stdio: ['ignore', 'pipe', 'ignore'] }).toString('utf8');
  const keyPem = /-----BEGIN PRIVATE KEY-----[\s\S]+?-----END PRIVATE KEY-----\n?/.exec(pem)?.[0];
  const certPem = /-----BEGIN CERTIFICATE-----[\s\S]+?-----END CERTIFICATE-----\n?/.exec(pem)?.[0];
  if (!keyPem || !certPem) throw new Refused('openssl did not return a key and a certificate');
  return { keyPem, certPem };
}
const certFacts = (certPem) => { const x = new X509Certificate(certPem);
  return { thumbprintSha256: x.fingerprint256.replace(/:/g, ''), thumbprintSha1: x.fingerprint.replace(/:/g, ''), subject: x.subject, validTo: new Date(x.validTo).toISOString() }; };

async function main(argv) {
  const mode = argv[0];
  if (!['dry', 'create', 'cleanup', 'readback'].includes(mode)) { out({ refused: 'usage: dry | create --expect <planSha256> | cleanup --expect <pilotAppId> | readback --expect <pilotAppId>' }); return 2; }
  let expect = null;
  for (let i = 1; i < argv.length; i++) {
    if (argv[i] !== '--expect' || expect || !argv[i + 1]) { out({ refused: `unknown argument ${argv[i]}` }); return 2; }
    expect = argv[++i];
  }
  if (mode === 'dry' && expect) { out({ refused: 'dry takes no --expect' }); return 2; }
  if (mode === 'create' && !/^[0-9a-f]{64}$/.test(expect ?? '')) { out({ refused: 'create needs --expect <planSha256 from dry>' }); return 2; }
  if ((mode === 'cleanup' || mode === 'readback') && !GUID.test(expect ?? '')) { out({ refused: `${mode} needs --expect <pilot appId from create>` }); return 2; }

  const { appSignIn, signInIo, mountedKeySource, PINNED_APP_IDS, DEV_TENANT, clientAssertion } = await import('/app/infra/devtenant/lib/app-auth.ts');
  const { assertDevTenant } = await import('/app/infra/devtenant/lib/tenant-pin.ts');
  if (DEV_TENANT.id !== TENANT_ID || DEV_TENANT.domain !== INITIAL_DOMAIN) { out({ refused: 'image DEV_TENANT mismatch' }); return 2; }
  if (String(PINNED_APP_IDS.build).toLowerCase() !== BUILD_APP_ID) { out({ refused: 'image build app id mismatch' }); return 2; }

  let bkey = await mountedKeySource().load('build');
  const s = await appSignIn(signInIo((u, init) => fetch(u, init), (l) => console.log(l)), 'build', PINNED_APP_IDS.build, bkey, new Date());
  bkey = null;
  const tok = s.token;
  const call = async (method, path, body) => {
    const url = path.startsWith(G + '/') ? path : G + path;
    const r = await fetch(url, { method, headers: { authorization: `Bearer ${tok}`, ...(body ? { 'content-type': 'application/json' } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) });
    const text = await r.text();
    let json = null; try { json = text ? JSON.parse(text) : null; } catch { json = null; }
    return { status: r.status, json };
  };
  const list = async (path) => {
    const all = []; let next = path;
    for (let n = 0; next; n++) {
      if (n > 20) throw new Refused(`${path}: more than 20 pages`);
      const r = await call('GET', next);
      if (r.status !== 200 || !Array.isArray(r.json?.value)) throw new Refused(`GET ${path.split('?')[0]} -> ${r.status}`);
      all.push(...r.json.value);
      next = r.json['@odata.nextLink'] ?? null;
      if (next && !next.startsWith(G + '/')) throw new Refused('nextLink outside Graph v1.0');
    }
    return all;
  };

  const org = await call('GET', '/organization?$select=id,verifiedDomains');
  const o = org.json?.value?.[0];
  assertDevTenant('organization', s.claims.tid, o);
  const initial = (o?.verifiedDomains ?? []).find((d) => d.isInitial)?.name ?? null;
  if (String(s.claims.tid).toLowerCase() !== TENANT_ID || String(o?.id).toLowerCase() !== TENANT_ID || String(initial).toLowerCase() !== INITIAL_DOMAIN) throw new Refused('tenant check failed');
  out({ step: 'tenant', tid: s.claims.tid, initialDomain: initial, signedInAs: BUILD_NAME, holds: BUILD_NEEDS.map((r) => [r, s.roles.includes(r)]) });

  const one = async (path, what) => { const l = await list(path); if (l.length !== 1) throw new Refused(`${l.length} ${what}, need exactly 1`); return l[0]; };
  const buildSp = await one(`/servicePrincipals?$filter=appId eq '${BUILD_APP_ID}'&$select=id,appId,displayName`, 'build SPs');
  const graphSp = await one(`/servicePrincipals?$filter=appId eq '${GRAPH_APP_ID}'&$select=id,appId,displayName,appRoles`, 'Graph SPs');
  const buildRead = () => list(`/servicePrincipals/${buildSp.id}/appRoleAssignments`);
  const pilotApps = () => list(`/applications?$filter=displayName eq '${PILOT_NAME}'&$select=id,appId,displayName,keyCredentials`);
  const pilotSps = () => list(`/servicePrincipals?$filter=displayName eq '${PILOT_NAME}'&$select=id,appId,displayName`);
  const buildUnchanged = async (wantSha) => sha(stateOf(await buildRead())) === wantSha;

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  /** Deleted pilot objects of one type, or null when the list cannot be read (never read as "none"). */
  const deletedPilot = async (type) => {
    try { return (await list(`/directory/deletedItems/microsoft.graph.${type}?$select=id,appId,displayName`)).filter((x) => x.displayName === PILOT_NAME); }
    catch { return null; }
  };
  /** C3/F-4: GETs only. Exactly one certificate credential ending by the deadline, no password credential, no owner. */
  const credCheck = async (appIdOf, wantSha1 = null) => {
    let a = null;
    for (let i = 0; i < 12 && a?.status !== 200; i++) { if (i) await sleep(5000); a = await call('GET', `/applications(appId='${appIdOf}')?$select=id,displayName,keyCredentials,passwordCredentials`); }
    if (a?.status !== 200) return { ok: false, reason: `GET application -> ${a?.status}` };
    const kc = a.json.keyCredentials ?? [], pc = a.json.passwordCredentials ?? [];
    const o = await call('GET', `/applications/${a.json.id}/owners?$select=id`);
    const ckiHex = kc[0]?.customKeyIdentifier ? Buffer.from(String(kc[0].customKeyIdentifier), 'base64').toString('hex').toUpperCase() : null;
    const end = kc[0]?.endDateTime ?? null;
    const r = { appId: appIdOf, objectId: a.json.id, displayNameOk: a.json.displayName === PILOT_NAME, keyCredentials: kc.length, type: kc[0]?.type ?? null,
      endDateTime: end, endOk: end !== null && new Date(end).getTime() <= PILOT_DEADLINE.getTime(), customKeyIdentifierHex: ckiHex,
      thumbprintMatches: wantSha1 ? ckiHex === wantSha1 : null, passwordCredentials: pc.length, ownersStatus: o.status,
      ownerIds: Array.isArray(o.json?.value) && !o.json['@odata.nextLink'] ? o.json.value.map((x) => String(x.id)) : null };
    // R2 (Argus 19-11): no owner, or exactly the build SP (it holds Application.ReadWrite.All anyway); anything else fails.
    r.ownersOk = Array.isArray(r.ownerIds) && (r.ownerIds.length === 0 || (r.ownerIds.length === 1 && r.ownerIds[0] === String(buildSp.id)));
    r.ok = r.displayNameOk && r.keyCredentials === 1 && r.type === 'AsymmetricX509Cert' && r.endOk && r.passwordCredentials === 0 && o.status === 200 && r.ownersOk;
    return r;
  };
  /** Remove one application object for good. Proof: a 204 on DELETE deletedItems/{id}, then three reads 5 s apart where the
   *  active app, the deleted item and the SP are all 404. A 404 alone is never proof (replication lag, attempt 2). */
  const purge = async (objId, appIdOf) => {
    let purged = false, quiet = 0;
    for (let i = 0; i < 36 && !(purged && quiet >= 3); i++) {
      if (i) await sleep(5000);
      const a = await call('GET', `/applications/${objId}?$select=id`);
      if (a.status === 200) {
        const d = await call('DELETE', `/applications/${objId}`); out({ step: 'write', method: 'DELETE', what: 'application', id: objId, status: d.status });
        quiet = 0; continue;
      }
      const di = await call('GET', `/directory/deletedItems/${objId}?$select=id`);
      if (di.status === 200) {
        const p = await call('DELETE', `/directory/deletedItems/${objId}`); out({ step: 'write', method: 'DELETE', what: 'deletedItems (permanent)', id: objId, status: p.status });
        if (p.status === 204) purged = true;
        quiet = 0; continue;
      }
      const sp = await call('GET', `/servicePrincipals(appId='${appIdOf}')?$select=id`);
      quiet = a.status === 404 && di.status === 404 && sp.status === 404 ? quiet + 1 : 0;
    }
    return { objId, purged, gone: purged && quiet >= 3 };
  };
  /** Deleted service principals of this appId, if the tenant keeps them: purge with the same 204 gate. */
  const purgeDeletedSps = async (appIdOf) => {
    const all = await deletedPilot('servicePrincipal');
    if (all === null) return { deletedSps: null, ok: false, note: 'deleted servicePrincipals list unreadable' };
    const l = all.filter((x) => x.appId === appIdOf);
    let ok = true;
    for (const x of l) {
      const p = await call('DELETE', `/directory/deletedItems/${x.id}`); out({ step: 'write', method: 'DELETE', what: 'deletedItems servicePrincipal', id: x.id, status: p.status });
      ok = ok && p.status === 204;
    }
    return { deletedSps: l.length, ok };
  };

  if (mode === 'readback') {
    const r = await credCheck(expect);
    out({ step: 'readback', ...r });
    return r.ok ? 0 : 6;
  }

  if (mode === 'cleanup') {
    const apps = await pilotApps(), sps = await pilotSps(), dels = await deletedPilot('application');
    if (apps.length > 1 || sps.length > 1 || apps.some((a) => a.appId !== expect) || sps.some((x) => x.appId !== expect)) throw new Refused('pilot apps/SPs do not match --expect exactly: nothing deleted');
    if (dels === null) throw new Refused('deleted applications list unreadable: nothing deleted');
    const targets = [...new Set([...apps.map((a) => a.id), ...dels.filter((d) => d.appId === expect).map((d) => d.id)])];
    const before = sha(stateOf(await buildRead()));
    out({ step: 'plan', mode, appObjectIds: targets, spId: sps[0]?.id ?? null, otherDeletedPilotApps: dels.filter((d) => d.appId !== expect).length, buildStateSha256: before });
    markWrote();
    const results = [];
    for (const id of targets) results.push(await purge(id, expect));
    const dsp = await purgeDeletedSps(expect);
    let quiet = 0;
    for (let i = 0; i < 6 && quiet < 3; i++) {
      if (i) await sleep(5000);
      const a = await call('GET', `/applications(appId='${expect}')?$select=id`);
      const sp = await call('GET', `/servicePrincipals(appId='${expect}')?$select=id`);
      quiet = a.status === 404 && sp.status === 404 ? quiet + 1 : 0;
    }
    const dl = await deletedPilot('application');
    const leftDeleted = dl === null ? null : dl.filter((d) => d.appId === expect).length;
    const unchanged = await buildUnchanged(before);
    // R1 (Argus 19-11): a cleanup that purged nothing is never ok.
    const ok = targets.length > 0 && results.every((r) => r.gone) && dsp.ok && quiet >= 3 && leftDeleted === 0 && unchanged;
    out({ step: 'read-back', purged: results, deletedServicePrincipals: dsp, applicationGone: quiet >= 3, servicePrincipalGone: quiet >= 3,
          deletedItemsLeft: leftDeleted, buildRolesUnchanged: unchanged, ok,
          note: 'Atlas then runs pilot-cluster-cleanup.sh key (Secret) and checks the keywriter is gone' });
    return ok ? 0 : 6;
  }

  const p = planCreate(buildSp, graphSp, await buildRead(), await pilotApps(), await pilotSps());
  const days = certDays(new Date());
  out({ step: 'plan', mode, buildSpId: p.buildSpId, graphSpId: p.graphSpId, buildRoleCount: BUILD_ROLE_COUNT, seven: p.roleId,
        certDays: days, deadline: PILOT_DEADLINE.toISOString(), buildStateSha256: p.buildStateSha256, planSha256: p.planSha256 });
  if (mode === 'dry') {
    const probe = makeCert(`${PILOT_NAME}-dry-probe`, days);    // proves openssl in the image; key discarded
    out({ step: 'openssl-probe', ...certFacts(probe.certPem), keyDiscarded: true });
    out({ step: 'done', mode, written: 0, note: 'dry run: Graph GETs only, nothing written' });
    return 0;
  }
  if (expect !== p.planSha256) throw new Refused(`plan sha256 ${p.planSha256} != dry-run ${expect}: something changed; nothing written`);

  // 1. Key pair in the pod; Secret once (create only; 409 = exists = refuse).
  const k = makeCert(PILOT_NAME, days);
  const facts = certFacts(k.certPem);
  if (new Date(facts.validTo) > PILOT_DEADLINE) throw new Refused('certificate would outlive the deadline');
  markWrote();
  const saTok = readFileSync(`${SA_DIR}/token`, 'utf8').trim();
  const sec = await fetch(`${K8S}/api/v1/namespaces/${NAMESPACE}/secrets`, { method: 'POST',
    headers: { authorization: `Bearer ${saTok}`, 'content-type': 'application/json' },
    body: JSON.stringify({ apiVersion: 'v1', kind: 'Secret', type: 'kubernetes.io/tls',
      metadata: { name: KEY_SECRET, namespace: NAMESPACE, labels: { 'vdhinfra.io/chg': 'chg-2026-11-18-001' }, annotations: { 'vdhinfra.io/thumbprint-sha256': facts.thumbprintSha256, 'vdhinfra.io/expires': facts.validTo } },
      data: { 'tls.key': Buffer.from(k.keyPem).toString('base64'), 'tls.crt': Buffer.from(k.certPem).toString('base64') } }) });
  let secJson = null; try { secJson = JSON.parse(await sec.text()); } catch { secJson = null; }
  const secOk = sec.status === 201 && Buffer.from(String(secJson?.data?.['tls.crt'] ?? ''), 'base64').toString('utf8') === k.certPem;
  secJson = null;
  out({ step: 'write', what: 'secret', name: KEY_SECRET, status: sec.status, certMatches: secOk, ...facts });
  if (!secOk) throw new Refused('secret not created (exists already, or RBAC): no Entra write');

  // 2. App with the certificate, SP, seven grants. SP and grant POSTs retry on 400/404 only (replication lag, attempt 2).
  const retryPost = async (path, body, label) => {
    let r = null;
    for (let i = 0; i < 12; i++) {
      if (i) await sleep(5000);
      r = await call('POST', path, body);
      out({ step: 'write', method: 'POST', what: label, status: r.status, attempt: i + 1, ...(label === 'servicePrincipal' ? { spId: r.json?.id ?? null } : {}) });
      if (r.status === 201 || (r.status !== 400 && r.status !== 404)) break;
    }
    return r;
  };
  const done = [];
  let ok = false, appId = null;
  try {
    const a = await call('POST', '/applications', { displayName: PILOT_NAME, signInAudience: 'AzureADMyOrg',
      notes: `chg-2026-11-18-001 throwaway; remove by ${PILOT_DEADLINE.toISOString()}`,
      keyCredentials: [{ type: 'AsymmetricX509Cert', usage: 'Verify', key: new X509Certificate(k.certPem).raw.toString('base64'), displayName: `CN=${PILOT_NAME}` }],
      requiredResourceAccess: [{ resourceAppId: GRAPH_APP_ID, resourceAccess: SEVEN.map((v) => ({ id: p.roleId[v], type: 'Role' })) }] });
    out({ step: 'write', method: 'POST', what: 'application', status: a.status, appId: a.json?.appId ?? null, objectId: a.json?.id ?? null });
    if (a.json?.id) { done.push({ app: a.json.id }); appId = a.json.appId; }
    if (a.status !== 201) throw new Refused('application not created');
    const sp = await retryPost('/servicePrincipals', { appId }, 'servicePrincipal');
    if (sp.status !== 201) throw new Refused('service principal not created');
    for (const v of SEVEN) {
      const w = await retryPost(`/servicePrincipals/${sp.json.id}/appRoleAssignments`, { principalId: sp.json.id, resourceId: p.graphSpId, appRoleId: p.roleId[v] }, `grant ${v}`);
      if (w.status !== 201) throw new Refused(`grant ${v} failed`);
    }
    // 3. Read-back: pilot exactly seven (3 good reads), build unchanged, the credential (F-4), then a real pilot sign-in.
    let good = 0;
    for (let i = 0; i < 12 && good < 3; i++) {
      if (i) await sleep(5000);
      good = pilotGrantsOk(graphSp, sp.json.id, await list(`/servicePrincipals/${sp.json.id}/appRoleAssignments`)) ? good + 1 : 0;
    }
    const unchanged = await buildUnchanged(p.buildStateSha256);
    out({ step: 'read-back', pilotExactlySeven: good >= 3, buildRolesUnchanged: unchanged });
    if (good < 3 || !unchanged) throw new Refused('read-back failed');
    const cred = await credCheck(appId, facts.thumbprintSha1);
    out({ step: 'credential-read-back', ...cred });
    if (!cred.ok) throw new Refused('credential read-back failed (F-4)');
    let session = null, last = '';
    for (let i = 0; i < 24 && !session; i++) {
      if (i) await sleep(10000);
      try { session = await pilotSignIn({ fetchFn: fetch, clientAssertion, buildGet: (pth) => call('GET', pth), pilotAppId: appId, key: k, now: new Date() }); }
      catch (e) { last = e.message; }
    }
    out({ step: 'pilot-sign-in', ok: Boolean(session), roles: session?.roles ?? null, lastRefusal: session ? null : last });
    ok = Boolean(session);
    session = null;
  } catch (e) { out({ step: 'error', message: e instanceof Refused ? e.message : `error: ${e?.message ?? e}`, cause: e?.cause?.code ?? null }); }
  if (ok) { out({ step: 'done', mode, pilotAppId: appId, rc: 0, next: 'Atlas removes the keywriter now; readback --expect ' + appId + ' before pilot jobs; cleanup --expect ' + appId }); return 0; }

  // Undo: purge the app (its SP and grants go with it) with the 204 gate; the Secret cannot be deleted by this SA.
  let undone = done.length === 0;
  if (done.length) {
    const r = await purge(done[0].app, appId);
    const dsp = await purgeDeletedSps(appId);
    undone = r.gone && dsp.ok;
    out({ step: 'undo', ...r, deletedServicePrincipals: dsp, pilotGone: undone });
  }
  out({ step: 'restore', restored: undone, buildRolesUnchanged: await buildUnchanged(p.buildStateSha256), secretLeft: KEY_SECRET, note: 'Atlas runs cleanup --expect <appId> if not restored, then pilot-cluster-cleanup.sh key' });
  return undone ? 5 : 6;
}

if (process.env.PA_NO_MAIN !== '1') {
  main(process.argv.slice(2)).then((c) => process.exit(c), (e) => { out({ [wrote ? 'failed' : 'refused']: e instanceof Refused ? e.message : `error: ${e?.message ?? e}`, cause: e?.cause?.code ?? null, wrote }); process.exit(wrote ? 6 : 2); });
}
