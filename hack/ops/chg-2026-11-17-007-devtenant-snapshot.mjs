// chg-2026-11-17-007 READ-ONLY dev-tenant 7m5b27gbc configuration snapshot for card tsk-2026-11-17-109 (passkey
// bootstrap tests). Runs INSIDE the devtenant image as a devtenant-build Job, signed in as atlas-devtenant-build via the
// image's appSignIn (tenant pin + self-check). GET only (v1.0 and beta); the token is never printed. Users are printed
// by alias (local part) only; group ids are resolved to display names. A refused call prints its status and code.
//   node /work/snapshot.mjs
// Exit: 0 done (refusals reported inline) | 2 refused (tenant pin) | 1 error.
const TENANT_ID = '95cf7dac-b898-4b02-a22a-1379e2fde497';
const INITIAL_DOMAIN = '7m5b27gbc.onmicrosoft.com';
const G = 'https://graph.microsoft.com/';
const out = (k, v) => console.log('RESULT ' + JSON.stringify({ [k]: v }));
const PREFIXES = ['pp-dev', 'pp-e2e', 'champion', 'worker', 'tp-'];
const METHODS = ['fido2', 'microsoftAuthenticator', 'temporaryAccessPass', 'sms', 'voice', 'softwareOath', 'email'];

async function main() {
  const { appSignIn, signInIo, mountedKeySource, PINNED_APP_IDS, DEV_TENANT } = await import('/app/infra/devtenant/lib/app-auth.ts');
  if (DEV_TENANT.id !== TENANT_ID || DEV_TENANT.domain !== INITIAL_DOMAIN) { out('refused', 'image DEV_TENANT mismatch'); return 2; }
  let key = await mountedKeySource().load('build');
  const s = await appSignIn(signInIo((u, init) => fetch(u, init), (l) => console.log(l)), 'build', PINNED_APP_IDS.build, key, new Date());
  key = null;
  const get = async (path) => {
    const url = G + path;
    if (!(url.startsWith(G + 'v1.0/') || url.startsWith(G + 'beta/'))) throw new Error('outside Graph');
    const r = await fetch(url, { method: 'GET', headers: { authorization: `Bearer ${s.token}`, ConsistencyLevel: 'eventual' } });
    let json = null; try { json = await r.json(); } catch { json = null; }
    if (r.status !== 200) return { __refused: `${r.status} ${json?.error?.code ?? ''}`.trim() };
    return json;
  };
  const all = async (path) => {
    let r = await get(path); if (r.__refused) return r;
    const v = [...(r.value ?? [])];
    while (r['@odata.nextLink']) { r = await get(r['@odata.nextLink'].slice(G.length)); if (r.__refused) break; v.push(...(r.value ?? [])); }
    return v;
  };
  const groupNames = new Map();
  const gname = async (id) => {
    if (!/^[0-9a-f-]{36}$/.test(String(id))) return id;
    if (!groupNames.has(id)) {
      const g = await get(`v1.0/groups/${id}?$select=displayName`);
      if (!g.__refused) { groupNames.set(id, `group:${g.displayName}`); }
      else {
        const u = await get(`v1.0/users/${id}?$select=userPrincipalName`);
        groupNames.set(id, u.__refused ? `id:${id.slice(0, 8)}` : `user:${String(u.userPrincipalName).split('@')[0]}`);
      }
    }
    return groupNames.get(id);
  };
  const targets = async (t) => Promise.all((t ?? []).map(async (x) => ({ ...x, id: await gname(x.id) })));

  // 8. organization (tenant proof) first
  const org = await get('v1.0/organization?$select=id,verifiedDomains');
  if (org.__refused) out('organization', org); else {
    const o = org.value?.[0] ?? {};
    out('organization', { tenantIdMatches: o.id === TENANT_ID, verifiedDomains: (o.verifiedDomains ?? []).map((d) => d.name) });
    if (o.id !== TENANT_ID) { out('refused', 'tenant id mismatch'); return 2; }
  }

  // 1. authentication methods policy (beta for passkeyProfiles)
  for (const ver of ['v1.0', 'beta']) {
    const p = await get(`${ver}/policies/authenticationMethodsPolicy`);
    if (p.__refused) { out(`authMethodsPolicy_${ver}`, p); continue; }
    const cfgs = {};
    // The policy GET returns authenticationMethodConfigurations empty for this app; read each configuration by id.
    const list = [];
    for (const id of METHODS) {
      const c = await get(`${ver}/policies/authenticationMethodsPolicy/authenticationMethodConfigurations/${id}`);
      if (c.__refused) { cfgs[id] = c; continue; }
      list.push(c);
    }
    for (const c of list) {
      const cid = METHODS.find((m) => m.toLowerCase() === String(c.id).toLowerCase());   // Graph returns e.g. 'Fido2'
      if (!cid) continue;
      const row = { state: c.state, includeTargets: await targets(c.includeTargets), excludeTargets: await targets(c.excludeTargets) };
      if (cid === 'fido2') {
        Object.assign(row, { isSelfServiceRegistrationAllowed: c.isSelfServiceRegistrationAllowed, isAttestationEnforced: c.isAttestationEnforced,
          keyRestrictions: c.keyRestrictions ?? null });
        if (c.passkeyProfiles) row.passkeyProfiles = await Promise.all(c.passkeyProfiles.map(async (pp) => ({ ...pp, includeTargets: await targets(pp.includeTargets) })));
        for (const k of Object.keys(c)) if (/passkey|profile/i.test(k) && !(k in row)) row[k] = c[k];
      }
      cfgs[cid] = row;
    }
    out(`authMethodsPolicy_${ver}`, { registrationEnforcement: p.registrationEnforcement ?? null,
      systemCredentialPreferences: p.systemCredentialPreferences ?? null, policyMigrationState: p.policyMigrationState ?? null, methods: cfgs });
  }

  // 4. Microsoft Authenticator feature settings (beta)
  const ma = await get('beta/policies/authenticationMethodsPolicy/authenticationMethodConfigurations/MicrosoftAuthenticator');
  if (ma.__refused) out('microsoftAuthenticator_beta', ma); else {
    const fs = ma.featureSettings ?? {};
    const fsOut = {};
    for (const [k, v] of Object.entries(fs)) fsOut[k] = { state: v?.state ?? v, includeTarget: v?.includeTarget ? { ...v.includeTarget, id: await gname(v.includeTarget.id) } : undefined };
    const extra = {}; for (const k of Object.keys(ma)) if (/passkey|deviceBound|fido/i.test(k)) extra[k] = ma[k];
    out('microsoftAuthenticator_beta', { state: ma.state, isSoftwareOathEnabled: ma.isSoftwareOathEnabled, featureSettings: fsOut, passkeyRelated: extra });
  }

  // 2. authentication strengths
  const st = await all('v1.0/policies/authenticationStrengthPolicies');
  out('authenticationStrengths', st.__refused ? st : st.map((x) => ({ name: x.displayName, type: x.policyType, allowedCombinations: x.allowedCombinations })));

  // 3. conditional access
  const ca = await all('v1.0/identity/conditionalAccess/policies');
  if (ca.__refused) out('conditionalAccess', ca); else {
    const rows = [];
    for (const p of ca) {
      const u = p.conditions?.users ?? {}; const a = p.conditions?.applications ?? {};
      rows.push({ name: p.displayName, state: p.state,
        users: { includeUsers: await Promise.all((u.includeUsers ?? []).map(gname)), excludeUsers: await Promise.all((u.excludeUsers ?? []).map(gname)),
          includeGroups: await Promise.all((u.includeGroups ?? []).map(gname)), excludeGroups: await Promise.all((u.excludeGroups ?? []).map(gname)),
          includeRoles: u.includeRoles ?? [], excludeRoles: u.excludeRoles ?? [] },
        applications: { include: a.includeApplications ?? [], exclude: a.excludeApplications ?? [], userActions: a.includeUserActions ?? [] },
        registersSecurityInfo: (a.includeUserActions ?? []).includes('urn:user:registersecurityinfo'),
        grant: { operator: p.grantControls?.operator ?? null, builtIn: p.grantControls?.builtInControls ?? [],
          authenticationStrength: p.grantControls?.authenticationStrength ? { name: p.grantControls.authenticationStrength.displayName, id: p.grantControls.authenticationStrength.id } : null } });
    }
    out('conditionalAccess', rows);
  }

  // 5. test users and their method types
  const users = await all('v1.0/users?$select=id,userPrincipalName,accountEnabled,assignedLicenses&$top=999');
  if (users.__refused) out('users', users); else {
    const skus = await all('v1.0/subscribedSkus');
    const skuName = new Map((skus.__refused ? [] : skus).map((k) => [k.skuId, k.skuPartNumber]));
    const mine = users.filter((u) => { const a = String(u.userPrincipalName).toLowerCase().split('@')[0]; return PREFIXES.some((p) => a.startsWith(p)); });
    for (const u of mine) {
      const alias = String(u.userPrincipalName).split('@')[0];
      const m = await all(`v1.0/users/${u.id}/authentication/methods`);
      const types = m.__refused ? m : [...new Set(m.map((x) => String(x['@odata.type'] ?? '').replace('#microsoft.graph.', '')))].sort();
      const strong = Array.isArray(types) ? types.filter((t) => t !== 'passwordAuthenticationMethod') : [];
      out('user', { alias, accountEnabled: u.accountEnabled, licenses: (u.assignedLicenses ?? []).map((l) => skuName.get(l.skuId) ?? l.skuId), methodTypes: types,
        onlySms: Array.isArray(types) && strong.length === 1 && strong[0] === 'phoneAuthenticationMethod',
        onlyWhfb: Array.isArray(types) && strong.length === 1 && strong[0] === 'windowsHelloForBusinessAuthenticationMethod' });
    }
    out('usersMatched', mine.length);
    // 7. subscribed SKUs
    out('subscribedSkus', skus.__refused ? skus : skus.map((k) => ({ sku: k.skuPartNumber, enabled: k.prepaidUnits?.enabled, consumed: k.consumedUnits, capabilityStatus: k.capabilityStatus })));
  }

  // 6. devices
  const dev = await all('v1.0/devices?$select=displayName,operatingSystem,trustType,isCompliant,registrationDateTime&$top=999');
  out('devices', dev.__refused ? dev : dev.map((d) => ({ name: d.displayName, os: d.operatingSystem, trustType: d.trustType, isCompliant: d.isCompliant, registered: d.registrationDateTime })));
  return 0;
}
main().then((x) => process.exit(x)).catch((e) => { out('error', String(e?.message ?? e).slice(0, 200)); process.exit(1); });
