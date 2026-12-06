// chg-2026-10-22-001 (team choice (a), Larry 22-10; AGR-098 dev tenant): remove ONE app role assignment, Microsoft Graph
// UserAuthMethod-Passkey.Read.All, from the E2E runner's service principal "PP E2E runner v0.1 (dev)" in the dev tenant.
// Why: the night E2E runs (backend A, passkeyRead=false) self-check the runner token for exactly the four ADR-026 roles
// and stopped exit 11 on this fifth role, which tapsim-v01 step 1f grants for backend B. tapsim-teardown would remove it
// too, but also deletes the simulator apps, group and FIDO2 profile, so it is not used.
//
// Runs INSIDE the devtenant image (passkey-point-devtenant a79ede4f), as a devtenant-build Job, with the image's own
// sign-in (lib/app-auth.ts appSignIn: tenant pin + self-check) as atlas-devtenant-build, which holds
// AppRoleAssignment.ReadWrite.All. No new permission, no new credential. The token stays in memory and is never printed.
//
//   node /work/runner-role-revoke.mjs dry
//   node /work/runner-role-revoke.mjs execute --expect <sha256 of the before state from the dry run>
//
// Exit: 0 ok (dry: GETs only) | 2 refused before any write | 5 read-back mismatch, restored | 6 read-back mismatch AND
// restore not verified. Every result line is one JSON object prefixed "RESULT ".
import { createHash } from 'node:crypto';

// Everything pinned here; no flag or environment variable changes it.
export const TENANT_ID = '95cf7dac-b898-4b02-a22a-1379e2fde497';
export const INITIAL_DOMAIN = '7m5b27gbc.onmicrosoft.com';
export const RUNNER_APP_ID = 'dca464ef-5b97-4d32-b80d-d98532b26652'; // passkey-point-e2e-config runnerAppId
export const RUNNER_NAME = 'PP E2E runner v0.1 (dev)'; // bootstrap-v01.json apps[key=runner].displayName
export const GRAPH_APP_ID = '00000003-0000-0000-c000-000000000000';
export const TARGET_ROLE = 'UserAuthMethod-Passkey.Read.All';
// e2e/src/guards.ts RUNNER_ROLES (ADR-026 section 1): the Graph roles the runner must hold afterwards, exactly.
export const EXPECTED_AFTER = Object.freeze(['AuditLog.Read.All', 'Policy.Read.All', 'User.Read.All', 'UserAuthMethod-TAP.Read.All']);
const G = 'https://graph.microsoft.com/v1.0';

export const sha = (v) => createHash('sha256').update(JSON.stringify(v)).digest('hex');
const out = (o) => console.log('RESULT ' + JSON.stringify(o));
class Refused extends Error {}

/** The state the --expect hash covers: every assignment of the runner (any resource), by ids only, sorted. */
export const stateOf = (assignments) => assignments.map((a) => ({ id: String(a.id), resourceId: String(a.resourceId), appRoleId: String(a.appRoleId) }))
  .sort((x, y) => (x.id < y.id ? -1 : x.id > y.id ? 1 : 0));
const sorted = (a) => [...a].sort();
const sameList = (a, b) => a.length === b.length && sorted(a).every((x, i) => x === sorted(b)[i]);

/**
 * Pure: from the runner SP, the Graph SP and the runner's assignments, the one assignment to delete and the expected after
 * state. Refuses unless exactly one assignment matches (Graph resource + the target appRoleId) and the Graph roles left
 * are exactly EXPECTED_AFTER.
 */
export function plan(runnerSp, graphSp, assignments) {
  if (String(runnerSp.appId).toLowerCase() !== RUNNER_APP_ID) throw new Refused(`runner SP appId ${runnerSp.appId} != ${RUNNER_APP_ID}`);
  if (runnerSp.displayName !== RUNNER_NAME) throw new Refused(`runner SP displayName "${runnerSp.displayName}" != "${RUNNER_NAME}"`);
  if (String(graphSp.appId).toLowerCase() !== GRAPH_APP_ID) throw new Refused(`Graph SP appId ${graphSp.appId} is not Microsoft Graph`);
  const byValue = (graphSp.appRoles ?? []).filter((r) => r.value === TARGET_ROLE);
  if (byValue.length !== 1 || !(byValue[0].allowedMemberTypes ?? []).includes('Application')) throw new Refused(`Graph has ${byValue.length} application roles named ${TARGET_ROLE}, need exactly 1`);
  const roleId = String(byValue[0].id);
  const name = (id) => (graphSp.appRoles ?? []).find((r) => String(r.id) === String(id))?.value ?? null;
  for (const a of assignments) if (String(a.principalId) !== String(runnerSp.id)) throw new Refused(`assignment ${a.id} has principalId ${a.principalId}, not the runner SP`);
  const onGraph = assignments.filter((a) => String(a.resourceId) === String(graphSp.id));
  const unknown = onGraph.filter((a) => !name(a.appRoleId));
  if (unknown.length) throw new Refused(`${unknown.length} Graph assignments with an appRoleId Graph does not name`);
  const matches = onGraph.filter((a) => String(a.appRoleId) === roleId);
  if (matches.length !== 1) throw new Refused(`${matches.length} assignments of ${TARGET_ROLE} on the runner, need exactly 1: nothing to write`);
  const graphBefore = onGraph.map((a) => name(a.appRoleId));
  const graphAfter = onGraph.filter((a) => a.id !== matches[0].id).map((a) => name(a.appRoleId));
  if (!sameList(graphAfter, EXPECTED_AFTER) || new Set(graphAfter).size !== graphAfter.length) throw new Refused(`after the delete the runner's Graph roles would be [${sorted(graphAfter).join(', ')}], not exactly [${EXPECTED_AFTER.join(', ')}]`);
  const others = assignments.filter((a) => String(a.resourceId) !== String(graphSp.id));
  const before = stateOf(assignments);
  return {
    runnerSpId: String(runnerSp.id), graphSpId: String(graphSp.id), roleId, assignmentId: String(matches[0].id),
    before, beforeSha256: sha(before),
    beforeRoles: onGraph.map((a) => ({ role: name(a.appRoleId), appRoleId: String(a.appRoleId), assignmentId: String(a.id) })).sort((x, y) => (x.role < y.role ? -1 : 1)),
    otherAssignments: others.map((a) => ({ resource: a.resourceDisplayName ?? null, resourceId: String(a.resourceId), appRoleId: String(a.appRoleId), assignmentId: String(a.id) })),
    othersSha256: sha(stateOf(others)),
    graphBefore: sorted(graphBefore), graphAfter: sorted(graphAfter),
    after: stateOf(assignments.filter((a) => a.id !== matches[0].id)),
  };
}

/** Pure: does a fresh read equal the planned after state (target gone, the four exactly, other resources unchanged)? */
export function afterOk(p, graphSp, assignments) {
  const name = (id) => (graphSp.appRoles ?? []).find((r) => String(r.id) === String(id))?.value ?? null;
  const onGraph = assignments.filter((a) => String(a.resourceId) === p.graphSpId);
  return !assignments.some((a) => String(a.id) === p.assignmentId || (String(a.resourceId) === p.graphSpId && String(a.appRoleId) === p.roleId))
    && sameList(onGraph.map((a) => name(a.appRoleId)), EXPECTED_AFTER)
    && sha(stateOf(assignments.filter((a) => String(a.resourceId) !== p.graphSpId))) === p.othersSha256;
}

async function main(argv) {
  const mode = argv[0];
  if (mode !== 'dry' && mode !== 'execute') { out({ refused: 'usage: dry | execute --expect <sha256>' }); return 2; }
  let expect = null;
  for (let i = 1; i < argv.length; i++) {
    if (argv[i] !== '--expect' || !/^[0-9a-f]{64}$/.test(argv[i + 1] ?? '') || expect) { out({ refused: `unknown argument ${argv[i]}` }); return 2; }
    expect = argv[++i];
  }
  if (mode === 'execute' && !expect) { out({ refused: 'execute needs --expect <the dry-run beforeSha256>' }); return 2; }
  if (mode === 'dry' && expect) { out({ refused: 'dry takes no --expect' }); return 2; }

  const { appSignIn, signInIo, mountedKeySource, PINNED_APP_IDS, DEV_TENANT } = await import('/app/infra/devtenant/lib/app-auth.ts');
  const { assertDevTenant } = await import('/app/infra/devtenant/lib/tenant-pin.ts');
  if (DEV_TENANT.id !== TENANT_ID || DEV_TENANT.domain !== INITIAL_DOMAIN) { out({ refused: `image DEV_TENANT ${DEV_TENANT.id} ${DEV_TENANT.domain} != ${TENANT_ID} ${INITIAL_DOMAIN}` }); return 2; }

  let key = await mountedKeySource().load('build');
  const io = signInIo((u, init) => fetch(u, init), (l) => console.log(l));
  const s = await appSignIn(io, 'build', PINNED_APP_IDS.build, key, new Date());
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

  // Tenant: token tid (appSignIn asserted it) AND the organisation, with the initial domain.
  const org = await call('GET', '/organization?$select=id,verifiedDomains');
  const o = org.json?.value?.[0];
  assertDevTenant('organization', s.claims.tid, o);
  const initial = (o?.verifiedDomains ?? []).find((d) => d.isInitial)?.name ?? null;
  if (String(s.claims.tid).toLowerCase() !== TENANT_ID || String(o?.id).toLowerCase() !== TENANT_ID || String(initial).toLowerCase() !== INITIAL_DOMAIN) throw new Refused(`tenant check: tid ${s.claims.tid}, org ${o?.id}, initial domain ${initial}`);
  out({ step: 'tenant', tid: s.claims.tid, organizationId: o.id, initialDomain: initial, signedInAs: 'atlas-devtenant-build', appId: PINNED_APP_IDS.build, roles: s.roles.length, holdsAppRoleAssignmentWrite: s.roles.includes('AppRoleAssignment.ReadWrite.All') });

  // The runner SP: exactly one by appId, and its display name exact.
  const runners = await list(`/servicePrincipals?$filter=appId eq '${RUNNER_APP_ID}'&$select=id,appId,displayName,accountEnabled`);
  if (runners.length !== 1) throw new Refused(`${runners.length} service principals with appId ${RUNNER_APP_ID}, need exactly 1`);
  const byName = await list(`/servicePrincipals?$filter=displayName eq '${RUNNER_NAME.replace(/'/g, "''")}'&$select=id,appId`);
  if (byName.length !== 1 || byName[0].id !== runners[0].id) throw new Refused(`${byName.length} service principals named "${RUNNER_NAME}", or not the one with appId ${RUNNER_APP_ID}`);
  const graphs = await list(`/servicePrincipals?$filter=appId eq '${GRAPH_APP_ID}'&$select=id,appId,displayName,appRoles`);
  if (graphs.length !== 1) throw new Refused(`${graphs.length} Microsoft Graph service principals, need exactly 1`);
  const runnerSp = runners[0], graphSp = graphs[0];
  const readAssignments = () => list(`/servicePrincipals/${runnerSp.id}/appRoleAssignments`);

  const p = plan(runnerSp, graphSp, await readAssignments());
  out({ step: 'plan', mode, runner: { displayName: runnerSp.displayName, appId: runnerSp.appId, spId: p.runnerSpId, accountEnabled: runnerSp.accountEnabled },
        graphSpId: p.graphSpId, beforeRoles: p.beforeRoles, otherAssignments: p.otherAssignments, beforeSha256: p.beforeSha256, othersSha256: p.othersSha256,
        delete: { assignmentId: p.assignmentId, role: TARGET_ROLE, appRoleId: p.roleId, path: `/servicePrincipals/${p.runnerSpId}/appRoleAssignments/${p.assignmentId}` },
        graphAfter: p.graphAfter, afterSha256: sha(p.after) });
  if (mode === 'dry') { out({ step: 'done', mode, written: 0, note: 'dry run: GETs only, nothing written' }); return 0; }

  // Execute: the state must still be what the dry run showed.
  if (expect !== p.beforeSha256) throw new Refused(`before sha256 ${p.beforeSha256} != dry-run ${expect}: the runner's assignments changed since the dry run; nothing written`);
  const w = await call('DELETE', `/servicePrincipals/${p.runnerSpId}/appRoleAssignments/${p.assignmentId}`);
  out({ step: 'write', method: 'DELETE', assignmentId: p.assignmentId, role: TARGET_ROLE, status: w.status });
  if (w.status !== 204) { out({ step: 'write-failed', status: w.status, error: w.json?.error?.code ?? null }); return 2; }

  // Read-back: 3 good reads in a row (replication, BP2), within at most 12 reads 5 s apart; the assignment id 404s.
  let good = 0, cur = [];
  for (let i = 0; i < 12 && good < 3; i++) {
    if (i) await new Promise((r) => setTimeout(r, 5000));
    cur = await readAssignments();
    good = afterOk(p, graphSp, cur) ? good + 1 : 0;
  }
  const byId = await call('GET', `/servicePrincipals/${p.runnerSpId}/appRoleAssignments/${p.assignmentId}`);
  const name = (id) => (graphSp.appRoles ?? []).find((r) => String(r.id) === String(id))?.value ?? null;
  const nowRoles = sorted(cur.filter((a) => String(a.resourceId) === p.graphSpId).map((a) => name(a.appRoleId)));
  const ok = good >= 3 && byId.status === 404;
  out({ step: 'read-back', graphRoles: nowRoles, expected: [...EXPECTED_AFTER], goodReadsInARow: good, assignmentGet: byId.status, othersUnchanged: sha(stateOf(cur.filter((a) => String(a.resourceId) !== p.graphSpId))) === p.othersSha256, afterSha256: sha(stateOf(cur)), ok });
  if (ok) { out({ step: 'done', mode, written: 1, rc: 0 }); return 0; }

  // Mismatch: put the one assignment back, verify it is present, stop (the caller logs the incident).
  const present = (l) => l.some((a) => String(a.resourceId) === p.graphSpId && String(a.appRoleId) === p.roleId);
  let restored = present(cur), rs = null;
  if (!restored) {
    const r = await call('POST', `/servicePrincipals/${p.runnerSpId}/appRoleAssignments`, { principalId: p.runnerSpId, resourceId: p.graphSpId, appRoleId: p.roleId });
    rs = r.status;
    for (let i = 0; i < 6 && !restored; i++) { if (i) await new Promise((x) => setTimeout(x, 5000)); restored = present(await readAssignments()); }
  }
  out({ step: 'restore', status: rs, restored, note: restored ? `${TARGET_ROLE} is on the runner again (new assignment id)` : 'NOT restored: re-add by hand' });
  return restored ? 5 : 6;
}

// Always runs (a ConfigMap mount is a symlink). Only the local unit test sets RU_NO_MAIN=1.
if (process.env.RU_NO_MAIN !== '1') {
  main(process.argv.slice(2)).then((c) => process.exit(c), (e) => { out({ refused: e instanceof Refused ? e.message : `error: ${e?.message ?? e}` }); process.exit(2); });
}
