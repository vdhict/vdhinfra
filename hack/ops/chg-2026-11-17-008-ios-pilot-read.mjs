// chg-2026-11-17-008 READ-ONLY job 2 of the iOS web-enrollment pilot plan (tsk-2026-11-14-151), dev tenant 7m5b27gbc.
// devtenant-build Job as atlas-devtenant-build (tenant pin). GET only; a refused call prints status + code (the missing
// permission is named in the handoff). Token never printed.
const TENANT_ID = '95cf7dac-b898-4b02-a22a-1379e2fde497';
const INITIAL_DOMAIN = '7m5b27gbc.onmicrosoft.com';
const G = 'https://graph.microsoft.com/';
const out = (k, v) => console.log('RESULT ' + JSON.stringify({ [k]: v }));
async function main() {
  const { appSignIn, signInIo, mountedKeySource, PINNED_APP_IDS, DEV_TENANT } = await import('/app/infra/devtenant/lib/app-auth.ts');
  if (DEV_TENANT.id !== TENANT_ID || DEV_TENANT.domain !== INITIAL_DOMAIN) { out('refused', 'image DEV_TENANT mismatch'); return 2; }
  let key = await mountedKeySource().load('build');
  const s = await appSignIn(signInIo((u, init) => fetch(u, init), (l) => console.log(l)), 'build', PINNED_APP_IDS.build, key, new Date());
  key = null;
  const get = async (path) => {
    const r = await fetch(G + path, { headers: { authorization: `Bearer ${s.token}` } });
    let j = null; try { j = await r.json(); } catch { j = null; }
    return r.status === 200 ? j : { __refused: `${r.status} ${j?.error?.code ?? ''}`.trim() };
  };
  // 2a service plans
  const skus = await get('v1.0/subscribedSkus');
  if (skus.__refused) out('skus', skus); else for (const k of skus.value ?? []) {
    const plans = (k.servicePlans ?? []).map((p) => ({ name: p.servicePlanName, status: p.provisioningStatus }));
    const pick = plans;   // all plans (run 2: no name filter)
    out('sku', { sku: k.skuPartNumber, relevantPlans: pick, planCount: plans.length });
  }
  // 2b Intune
  const calls = {
    mdmAuthority: 'v1.0/organization?$select=mobileDeviceManagementAuthority',
    applePushCertificate: 'v1.0/deviceManagement/applePushNotificationCertificate',
    enrollmentConfigurations: 'v1.0/deviceManagement/deviceEnrollmentConfigurations',
    enrollmentProfiles: 'beta/deviceManagement/appleUserInitiatedEnrollmentProfiles',
    compliancePolicies: 'v1.0/deviceManagement/deviceCompliancePolicies?$select=displayName,id',
    configurationProfiles: 'v1.0/deviceManagement/deviceConfigurations?$select=displayName,id',
    mtdConnectors: 'v1.0/deviceManagement/mobileThreatDefenseConnectors',
  };
  for (const [k, p] of Object.entries(calls)) {
    const r = await get(p);
    if (r.__refused) { out(k, r); continue; }
    if (k === 'mdmAuthority') out(k, (r.value ?? []).map((o) => o.mobileDeviceManagementAuthority));
    else if (k === 'applePushCertificate') out(k, { present: !!r.appleIdentifier, appleIdentifierSet: !!r.appleIdentifier, expirationDateTime: r.expirationDateTime ?? null, lastModified: r.lastModifiedDateTime ?? null });
    else if (k === 'enrollmentConfigurations') out(k, (r.value ?? []).map((c) => ({ type: String(c['@odata.type'] ?? '').replace('#microsoft.graph.', ''), name: c.displayName, priority: c.priority, ios: c.iosRestriction ? { blocked: c.iosRestriction.platformBlocked, personalBlocked: c.iosRestriction.personalDeviceEnrollmentBlocked, min: c.iosRestriction.osMinimumVersion } : undefined })));
    else if (k === 'mtdConnectors') out(k, (r.value ?? []).map((c) => ({ id: c.id, state: c.partnerState, iosEnabled: c.iosEnabled, iosDeviceBlocked: c.iosDeviceBlockedOnMissingPartnerData })));
    else out(k, (r.value ?? []).map((c) => ({ type: String(c['@odata.type'] ?? '').replace('#microsoft.graph.', ''), name: c.displayName })));
  }
  return 0;
}
main().then((x) => process.exit(x)).catch((e) => { out('error', String(e?.message ?? e).slice(0, 200)); process.exit(1); });
