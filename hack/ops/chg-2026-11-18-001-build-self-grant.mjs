// chg-2026-11-18-001 (tsk-2026-11-14-151 job 1; Larry 18-11 052108, AGR-087 dev tenant without the owner's sign-in):
// atlas-devtenant-build grants ITSELF exactly seven Microsoft Graph application permissions, as appRoleAssignments on its
// own service principal. Nothing else. Execute only after Argus' verdict on precisely this self-grant (wo 18-11 review).
//   permanent (read):      Device.Read.All, DeviceManagementServiceConfig.Read.All,
//                          DeviceManagementConfiguration.Read.All, DeviceManagementManagedDevices.Read.All
//   pilot only (cleanup):  DeviceManagementServiceConfig.ReadWrite.All, DeviceManagementConfiguration.ReadWrite.All,
//                          DeviceManagementApps.ReadWrite.All
//
// Runs INSIDE the devtenant image (passkey-point-devtenant a79ede4f) as a devtenant-build Job, with the image's own
// sign-in (lib/app-auth.ts appSignIn: tenant pin + self-check) as atlas-devtenant-build, which already holds
// AppRoleAssignment.ReadWrite.All. No new credential. The token stays in memory and is never printed.
//
//   node /work/self-grant.mjs dry
//   node /work/self-grant.mjs grant        --expect <beforeSha256 from dry>
//   node /work/self-grant.mjs revoke-pilot --expect <beforeSha256 from dry>   (cleanup after the pilot: the three ReadWrite)
//
// Exit: 0 ok (dry: GETs only) | 2 refused before any write | 5 read-back mismatch, this run's writes undone |
// 6 read-back mismatch AND undo not verified. Every result line is one JSON object prefixed "RESULT ".
import { createHash } from 'node:crypto';

// Everything pinned here; no flag or environment variable changes it.
export const TENANT_ID = '95cf7dac-b898-4b02-a22a-1379e2fde497';
export const INITIAL_DOMAIN = '7m5b27gbc.onmicrosoft.com';
export const BUILD_APP_ID = '9d98adaf-499f-49b2-ba94-cab1a5e42514';
export const BUILD_NAME = 'atlas-devtenant-build';
export const GRAPH_APP_ID = '00000003-0000-0000-c000-000000000000';
export const PERMANENT = Object.freeze(['Device.Read.All', 'DeviceManagementServiceConfig.Read.All',
  'DeviceManagementConfiguration.Read.All', 'DeviceManagementManagedDevices.Read.All']);
export const PILOT = Object.freeze(['DeviceManagementServiceConfig.ReadWrite.All', 'DeviceManagementConfiguration.ReadWrite.All',
  'DeviceManagementApps.ReadWrite.All']);
export const SEVEN = Object.freeze([...PERMANENT, ...PILOT]);
const G = 'https://graph.microsoft.com/v1.0';

export const sha = (v) => createHash('sha256').update(JSON.stringify(v)).digest('hex');
const out = (o) => console.log('RESULT ' + JSON.stringify(o));
class Refused extends Error {}
export const stateOf = (as) => as.map((a) => ({ id: String(a.id), resourceId: String(a.resourceId), appRoleId: String(a.appRoleId) }))
  .sort((x, y) => (x.id < y.id ? -1 : x.id > y.id ? 1 : 0));
const sorted = (a) => [...a].sort();
const sameList = (a, b) => a.length === b.length && sorted(a).every((x, i) => x === sorted(b)[i]);

/** Pure: resolve the seven role ids and, per mode, what to add or remove. Refuses on any ambiguity. */
export function plan(mode, buildSp, graphSp, assignments) {
  if (String(buildSp.appId).toLowerCase() !== BUILD_APP_ID) throw new Refused(`SP appId ${buildSp.appId} != ${BUILD_APP_ID}`);
  if (buildSp.displayName !== BUILD_NAME) throw new Refused(`SP displayName "${buildSp.displayName}" != "${BUILD_NAME}"`);
  if (String(graphSp.appId).toLowerCase() !== GRAPH_APP_ID) throw new Refused(`Graph SP appId ${graphSp.appId} is not Microsoft Graph`);
  const roleId = {};
  for (const v of SEVEN) {
    const m = (graphSp.appRoles ?? []).filter((r) => r.value === v && (r.allowedMemberTypes ?? []).includes('Application'));
    if (m.length !== 1) throw new Refused(`Graph has ${m.length} application roles named ${v}, need exactly 1`);
    roleId[v] = String(m[0].id);
  }
  const name = (id) => (graphSp.appRoles ?? []).find((r) => String(r.id) === String(id))?.value ?? null;
  for (const a of assignments) if (String(a.principalId) !== String(buildSp.id)) throw new Refused(`assignment ${a.id} principalId is not the build SP`);
  const onGraph = assignments.filter((a) => String(a.resourceId) === String(graphSp.id));
  if (onGraph.some((a) => !name(a.appRoleId))) throw new Refused('a Graph assignment with an appRoleId Graph does not name');
  const graphBefore = onGraph.map((a) => name(a.appRoleId));
  if (new Set(graphBefore).size !== graphBefore.length) throw new Refused('duplicate Graph role assignments on the build SP');
  const others = assignments.filter((a) => String(a.resourceId) !== String(graphSp.id));
  let add = [], remove = [], graphAfter;
  if (mode === 'revoke-pilot') {
    remove = onGraph.filter((a) => PILOT.includes(name(a.appRoleId))).map((a) => ({ role: name(a.appRoleId), assignmentId: String(a.id) }));
    if (!remove.length) throw new Refused('none of the three pilot roles is assigned: nothing to remove');
    graphAfter = graphBefore.filter((v) => !PILOT.includes(v));
  } else {
    add = SEVEN.filter((v) => !graphBefore.includes(v)).map((v) => ({ role: v, appRoleId: roleId[v] }));
    if (mode === 'grant' && !add.length) throw new Refused('all seven already assigned: nothing to write');
    graphAfter = [...graphBefore, ...add.map((x) => x.role)];
  }
  const before = stateOf(assignments);
  return { buildSpId: String(buildSp.id), graphSpId: String(graphSp.id), roleId, add, remove,
    before, beforeSha256: sha(before), othersSha256: sha(stateOf(others)),
    graphBefore: sorted(graphBefore), graphAfter: sorted(graphAfter) };
}

export function afterOk(p, graphSp, assignments) {
  const name = (id) => (graphSp.appRoles ?? []).find((r) => String(r.id) === String(id))?.value ?? null;
  const roles = assignments.filter((a) => String(a.resourceId) === p.graphSpId).map((a) => name(a.appRoleId));
  return sameList(roles, p.graphAfter) && sha(stateOf(assignments.filter((a) => String(a.resourceId) !== p.graphSpId))) === p.othersSha256;
}

async function main(argv) {
  const mode = argv[0];
  if (!['dry', 'grant', 'revoke-pilot'].includes(mode)) { out({ refused: 'usage: dry | grant --expect <sha> | revoke-pilot --expect <sha>' }); return 2; }
  let expect = null;
  for (let i = 1; i < argv.length; i++) {
    if (argv[i] !== '--expect' || !/^[0-9a-f]{64}$/.test(argv[i + 1] ?? '') || expect) { out({ refused: `unknown argument ${argv[i]}` }); return 2; }
    expect = argv[++i];
  }
  if (mode !== 'dry' && !expect) { out({ refused: `${mode} needs --expect <the dry-run beforeSha256>` }); return 2; }
  if (mode === 'dry' && expect) { out({ refused: 'dry takes no --expect' }); return 2; }

  const { appSignIn, signInIo, mountedKeySource, PINNED_APP_IDS, DEV_TENANT } = await import('/app/infra/devtenant/lib/app-auth.ts');
  const { assertDevTenant } = await import('/app/infra/devtenant/lib/tenant-pin.ts');
  if (DEV_TENANT.id !== TENANT_ID || DEV_TENANT.domain !== INITIAL_DOMAIN) { out({ refused: 'image DEV_TENANT mismatch' }); return 2; }
  if (String(PINNED_APP_IDS.build).toLowerCase() !== BUILD_APP_ID) { out({ refused: 'image build app id mismatch' }); return 2; }

  let key = await mountedKeySource().load('build');
  const s = await appSignIn(signInIo((u, init) => fetch(u, init), (l) => console.log(l)), 'build', PINNED_APP_IDS.build, key, new Date());
  key = null;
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
  if (String(s.claims.tid).toLowerCase() !== TENANT_ID || String(o?.id).toLowerCase() !== TENANT_ID || String(initial).toLowerCase() !== INITIAL_DOMAIN) throw new Refused(`tenant check: tid ${s.claims.tid}, org ${o?.id}, initial ${initial}`);
  out({ step: 'tenant', tid: s.claims.tid, organizationId: o.id, initialDomain: initial, signedInAs: BUILD_NAME, holdsAppRoleAssignmentWrite: s.roles.includes('AppRoleAssignment.ReadWrite.All') });

  const sps = await list(`/servicePrincipals?$filter=appId eq '${BUILD_APP_ID}'&$select=id,appId,displayName,accountEnabled`);
  if (sps.length !== 1) throw new Refused(`${sps.length} service principals with appId ${BUILD_APP_ID}, need exactly 1`);
  const graphs = await list(`/servicePrincipals?$filter=appId eq '${GRAPH_APP_ID}'&$select=id,appId,displayName,appRoles`);
  if (graphs.length !== 1) throw new Refused(`${graphs.length} Microsoft Graph service principals, need exactly 1`);
  const buildSp = sps[0], graphSp = graphs[0];
  const read = () => list(`/servicePrincipals/${buildSp.id}/appRoleAssignments`);

  const p = plan(mode, buildSp, graphSp, await read());
  out({ step: 'plan', mode, buildSpId: p.buildSpId, graphSpId: p.graphSpId, graphBefore: p.graphBefore, add: p.add, remove: p.remove,
        graphAfter: p.graphAfter, beforeSha256: p.beforeSha256, othersSha256: p.othersSha256 });
  if (mode === 'dry') { out({ step: 'done', mode, written: 0, note: 'dry run: GETs only, nothing written' }); return 0; }
  if (expect !== p.beforeSha256) throw new Refused(`before sha256 ${p.beforeSha256} != dry-run ${expect}: assignments changed since the dry run; nothing written`);

  const done = [];   // {kind:'added', assignmentId, role} | {kind:'removed', role, appRoleId}
  let failed = false;
  for (const x of p.add) {
    const w = await call('POST', `/servicePrincipals/${p.buildSpId}/appRoleAssignments`, { principalId: p.buildSpId, resourceId: p.graphSpId, appRoleId: x.appRoleId });
    out({ step: 'write', method: 'POST', role: x.role, status: w.status, assignmentId: w.json?.id ?? null });
    if (w.status !== 201) { failed = true; break; }
    done.push({ kind: 'added', assignmentId: String(w.json.id), role: x.role });
  }
  for (const x of failed ? [] : p.remove) {
    const w = await call('DELETE', `/servicePrincipals/${p.buildSpId}/appRoleAssignments/${x.assignmentId}`);
    out({ step: 'write', method: 'DELETE', role: x.role, status: w.status });
    if (w.status !== 204) { failed = true; break; }
    done.push({ kind: 'removed', role: x.role, appRoleId: p.roleId[x.role] });
  }

  let good = 0, cur = [];
  for (let i = 0; !failed && i < 12 && good < 3; i++) {
    if (i) await new Promise((r) => setTimeout(r, 5000));
    cur = await read();
    good = afterOk(p, graphSp, cur) ? good + 1 : 0;
  }
  const name = (id) => (graphSp.appRoles ?? []).find((r) => String(r.id) === String(id))?.value ?? null;
  const ok = !failed && good >= 3;
  out({ step: 'read-back', graphRoles: sorted(cur.filter((a) => String(a.resourceId) === p.graphSpId).map((a) => name(a.appRoleId))),
        expected: p.graphAfter, goodReadsInARow: good, othersUnchanged: sha(stateOf(cur.filter((a) => String(a.resourceId) !== p.graphSpId))) === p.othersSha256, ok });
  if (ok) { out({ step: 'done', mode, written: done.length, rc: 0 }); return 0; }

  // Undo exactly this run's writes, then verify the before role set.
  for (const d of [...done].reverse()) {
    const r = d.kind === 'added'
      ? await call('DELETE', `/servicePrincipals/${p.buildSpId}/appRoleAssignments/${d.assignmentId}`)
      : await call('POST', `/servicePrincipals/${p.buildSpId}/appRoleAssignments`, { principalId: p.buildSpId, resourceId: p.graphSpId, appRoleId: d.appRoleId });
    out({ step: 'undo', kind: d.kind, role: d.role, status: r.status });
  }
  let restored = false;
  for (let i = 0; i < 6 && !restored; i++) {
    if (i) await new Promise((x) => setTimeout(x, 5000));
    const l = await read();
    restored = sameList(l.filter((a) => String(a.resourceId) === p.graphSpId).map((a) => name(a.appRoleId)), p.graphBefore);
  }
  out({ step: 'restore', restored, note: restored ? 'Graph roles back to the before set' : 'NOT restored: fix by hand from the plan line' });
  return restored ? 5 : 6;
}

// Always runs (a ConfigMap mount is a symlink). Only the local unit test sets SG_NO_MAIN=1.
if (process.env.SG_NO_MAIN !== '1') {
  main(process.argv.slice(2)).then((c) => process.exit(c), (e) => { out({ refused: e instanceof Refused ? e.message : `error: ${e?.message ?? e}` }); process.exit(2); });
}
