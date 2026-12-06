// chg-2026-11-17-008 READ-ONLY: current Graph application permissions (appRoleAssignments) of atlas-devtenant-build and of
// any devtenant ops app, for the consent list of job 1 (tsk-2026-11-14-151). GET only, names only, token never printed.
const TENANT_ID = '95cf7dac-b898-4b02-a22a-1379e2fde497';
const INITIAL_DOMAIN = '7m5b27gbc.onmicrosoft.com';
const G = 'https://graph.microsoft.com/v1.0/';
const out = (k, v) => console.log('RESULT ' + JSON.stringify({ [k]: v }));
async function main() {
  const { appSignIn, signInIo, mountedKeySource, PINNED_APP_IDS, DEV_TENANT } = await import('/app/infra/devtenant/lib/app-auth.ts');
  if (DEV_TENANT.id !== TENANT_ID || DEV_TENANT.domain !== INITIAL_DOMAIN) { out('refused', 'image DEV_TENANT mismatch'); return 2; }
  let key = await mountedKeySource().load('build');
  const s = await appSignIn(signInIo((u, init) => fetch(u, init), (l) => console.log(l)), 'build', PINNED_APP_IDS.build, key, new Date());
  key = null;
  const get = async (p) => { const r = await fetch(G + p, { headers: { authorization: `Bearer ${s.token}`, ConsistencyLevel: 'eventual' } }); let j = null; try { j = await r.json(); } catch {} return r.status === 200 ? j : { __refused: `${r.status} ${j?.error?.code ?? ''}`.trim() }; };
  const graph = await get(`servicePrincipals(appId='00000003-0000-0000-c000-000000000000')?$select=id,appRoles`);
  if (graph.__refused) { out('graphSp', graph); return 0; }
  const roleName = new Map((graph.appRoles ?? []).map((r) => [r.id, r.value]));
  const sps = await get(`servicePrincipals?$filter=startsWith(displayName,'atlas-devtenant') or startsWith(displayName,'passkey-point-devtenant') or startsWith(displayName,'PP-DEV')&$select=id,appId,displayName&$count=true`);
  if (sps.__refused) { out('sps', sps); return 0; }
  for (const sp of sps.value ?? []) {
    const a = await get(`servicePrincipals/${sp.id}/appRoleAssignments`);
    out('app', { name: sp.displayName, appId: sp.appId, graphAppPermissions: a.__refused ? a : (a.value ?? []).filter((x) => x.resourceId === graph.id).map((x) => roleName.get(x.appRoleId) ?? x.appRoleId).sort() });
  }
  return 0;
}
main().then((x) => process.exit(x)).catch((e) => { out('error', String(e?.message ?? e).slice(0, 200)); process.exit(1); });
