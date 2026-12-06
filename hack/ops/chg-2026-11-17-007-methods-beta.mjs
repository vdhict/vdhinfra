// chg-2026-11-17-007 READ-ONLY follow-up: beta /users/{id}/authentication/methods type names for two dev-tenant personas.
// devtenant-build Job, atlas-devtenant-build via appSignIn (tenant pin). GET only, token never printed, alias only.
const TENANT_ID = '95cf7dac-b898-4b02-a22a-1379e2fde497';
const INITIAL_DOMAIN = '7m5b27gbc.onmicrosoft.com';
const ALIASES = ['pp-e2e-ngws-sim-tp', 'pp-e2e-tp-password'];
const out = (k, v) => console.log('RESULT ' + JSON.stringify({ [k]: v }));
async function main() {
  const { appSignIn, signInIo, mountedKeySource, PINNED_APP_IDS, DEV_TENANT } = await import('/app/infra/devtenant/lib/app-auth.ts');
  if (DEV_TENANT.id !== TENANT_ID || DEV_TENANT.domain !== INITIAL_DOMAIN) { out('refused', 'image DEV_TENANT mismatch'); return 2; }
  let key = await mountedKeySource().load('build');
  const s = await appSignIn(signInIo((u, init) => fetch(u, init), (l) => console.log(l)), 'build', PINNED_APP_IDS.build, key, new Date());
  key = null;
  const get = async (path) => {
    const r = await fetch('https://graph.microsoft.com/' + path, { headers: { authorization: `Bearer ${s.token}` } });
    let j = null; try { j = await r.json(); } catch { j = null; }
    return r.status === 200 ? j : { __refused: `${r.status} ${j?.error?.code ?? ''}`.trim() };
  };
  for (const a of ALIASES) {
    const upn = `${a}@${INITIAL_DOMAIN}`;
    for (const ver of ['beta', 'v1.0']) {
      const m = await get(`${ver}/users/${encodeURIComponent(upn)}/authentication/methods`);
      out('methods', { alias: a, endpoint: ver, types: m.__refused ? m : [...new Set((m.value ?? []).map((x) => String(x['@odata.type'] ?? '').replace('#microsoft.graph.', '')))].sort() });
    }
  }
  return 0;
}
main().then((x) => process.exit(x)).catch((e) => { out('error', String(e?.message ?? e).slice(0, 200)); process.exit(1); });
