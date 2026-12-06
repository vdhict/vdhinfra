// chg-2026-11-19-005 (tsk-2026-11-14-151): tenant jobs 1-7 of the iOS web-enrollment pilot test plan, dev tenant 7m5b27gbc
// ONLY, pilot group only, team test data. Runs INSIDE the devtenant image (a79ede4f) as devtenant-build Jobs, next to
// pilot-app.mjs (chg-2026-11-18-001 rev2b, imported with PA_NO_MAIN=1 for the pure checks).
//
// Who signs in (Argus C6, chg-2026-11-18-001):
//   build key only  : snapshot, job2a, job2c, job3, job3b, job6   (rights the build app already holds; no new grants)
//   build + pilot   : preflight   GET-only F2/F3 via pilotSignIn(); prints nothing but ids and the role list
//   pilot key only  : job2b, job5, job7   (the seven Intune rights; the build key is NOT mounted in these pods)
//
//   node /work/jobs.mjs snapshot                         GETs: CA policies (full), TAP config, SKUs, org, pilot objects
//   node /work/jobs.mjs preflight                        pilot sign-in incl. F2/F3 with the build token (GET only)
//   node /work/jobs.mjs job2a                            GETs: service plans of DEVELOPERPACK_V2_E5 (MDE, GSA plans)
//   node /work/jobs.mjs job2b                            GETs with the pilot token: APNs cert, enrollment, profiles, MTD
//   node /work/jobs.mjs job3                             user pp-e2e-ios-web-1, group PP-IOS-WEB-PILOT, member, licence,
//                                                        group into the TAP policy targets. No TAP is issued.
//   node /work/jobs.mjs job2c                            CA What If (POST evaluate, read semantics) for the pilot user,
//                                                        plus a static scope check of every policy
//   node /work/jobs.mjs job3b --policies <id,id>         exclude the pilot group from exactly these enabled CA policies
//   node /work/jobs.mjs job5                             SSO extension, Authenticator required, web enrollment profile,
//                                                        compliance policy; all assigned to the pilot group only
//   node /work/jobs.mjs job6                             two CA policies, pilot group only, report-only
//   node /work/jobs.mjs job7                             Zscaler Client Connector required + app config (placeholders)
//
// Every write is idempotent by displayName (an existing object with the exact name is reused, never duplicated) and read
// back. Graph replication lag: writes on a fresh object retry on 400/404 (12x5 s). Tokens, passwords and keys are never
// printed; only ids, names of the team test objects, statuses and error codes. Exit: 0 ok | 2 refused before any write |
// 6 failed after a write (state in RESULT lines; the cleanup in section 3 of the plan removes everything named PP-IOS-WEB).
import { readFileSync } from 'node:fs';
import { randomBytes } from 'node:crypto';

process.env.PA_NO_MAIN = '1';
const PA = await import('/work/pilot-app.mjs');
const { TENANT_ID, INITIAL_DOMAIN, PILOT_DEADLINE, Refused } = PA;
const PILOT_APP_ID = 'ae3974c2-14d1-4b42-8f98-f99d01f9f9ad';      // chg-2026-11-18-001 create 10:19Z
const UPN = `pp-e2e-ios-web-1@${INITIAL_DOMAIN}`;
const GROUP = 'PP-IOS-WEB-PILOT';
const SKU = 'DEVELOPERPACK_V2_E5';
const PFX = 'PP-IOS-WEB-PILOT';
const GV = 'https://graph.microsoft.com/v1.0', GB = 'https://graph.microsoft.com/beta';
const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const out = (o) => console.log('RESULT ' + JSON.stringify(o));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let wrote = false;

function client(tok) {
  const call = async (method, url, body) => {
    const u = url.startsWith('https://') ? url : GV + url;
    if (!u.startsWith('https://graph.microsoft.com/')) throw new Refused('URL outside Graph');
    if (method !== 'GET') wrote = wrote || !/\/evaluate$/.test(u);
    const r = await fetch(u, { method, headers: { authorization: `Bearer ${tok}`, ...(body ? { 'content-type': 'application/json' } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) });
    const text = await r.text();
    let json = null; try { json = text ? JSON.parse(text) : null; } catch { json = null; }
    return { status: r.status, json, code: json?.error?.code ?? null };
  };
  const list = async (url) => {
    const all = []; let next = url;
    for (let n = 0; next; n++) {
      if (n > 20) throw new Refused(`${url}: more than 20 pages`);
      const r = await call('GET', next);
      if (r.status !== 200 || !Array.isArray(r.json?.value)) return { status: r.status, code: r.code, value: null };
      all.push(...r.json.value); next = r.json['@odata.nextLink'] ?? null;
    }
    return { status: 200, value: all };
  };
  /** POST that retries on 400/404 only (replication lag on fresh objects). */
  const post = async (url, body, label, okStatus = [200, 201, 204]) => {
    let r = null;
    for (let i = 0; i < 12; i++) {
      if (i) await sleep(5000);
      r = await call('POST', url, body);
      if (okStatus.includes(r.status) || (r.status !== 400 && r.status !== 404)) break;
    }
    out({ step: 'write', what: label, status: r.status, code: r.code, id: r.json?.id ?? null, ...(r.status >= 400 ? { message: String(r.json?.error?.message ?? '').slice(0, 400) } : {}) });
    return r;
  };
  return { call, list, post };
}

async function buildClient() {
  const { appSignIn, signInIo, mountedKeySource, PINNED_APP_IDS, DEV_TENANT } = await import('/app/infra/devtenant/lib/app-auth.ts');
  if (DEV_TENANT.id !== TENANT_ID || DEV_TENANT.domain !== INITIAL_DOMAIN) throw new Refused('image DEV_TENANT mismatch');
  let key = await mountedKeySource().load('build');
  const s = await appSignIn(signInIo((u, init) => fetch(u, init), (l) => console.log(l)), 'build', PINNED_APP_IDS.build, key, new Date());
  key = null;
  if (String(s.claims.tid).toLowerCase() !== TENANT_ID) throw new Refused('build token tid mismatch');
  return client(s.token);
}

function pilotKey() {
  const d = '/var/run/secrets/devtenant/pilot';
  return { keyPem: readFileSync(`${d}/tls.key`, 'utf8'), certPem: readFileSync(`${d}/tls.crt`, 'utf8') };
}

/** Pilot workload sign-in (no build key in this pod): token-stage checks only; F2/F3 ran in the preflight Job. */
async function pilotClient() {
  const now = new Date();
  if (now.getTime() >= PILOT_DEADLINE.getTime()) throw new Refused('after the pilot deadline');
  const { clientAssertion } = await import('/app/infra/devtenant/lib/app-auth.ts');
  let key = pilotKey();
  const r = await fetch(`https://login.microsoftonline.com/${TENANT_ID}/oauth2/v2.0/token`, { method: 'POST',
    headers: { 'content-type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ grant_type: 'client_credentials', client_id: PILOT_APP_ID, scope: 'https://graph.microsoft.com/.default',
      client_assertion_type: 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer', client_assertion: clientAssertion(PILOT_APP_ID, key, now) }).toString() });
  key = null;
  let j = null; try { j = JSON.parse(await r.text()); } catch { j = null; }
  if (r.status !== 200 || typeof j?.access_token !== 'string') throw new Refused(`pilot token refused (${r.status} ${String(j?.error ?? '')})`);
  const claims = JSON.parse(Buffer.from(j.access_token.split('.')[1], 'base64url').toString('utf8'));
  const oid = PA.checkPilotClaims(claims, PILOT_APP_ID);
  out({ step: 'pilot-sign-in', oid, roles: [...claims.roles].sort() });
  return client(j.access_token);
}

const strip = (o) => JSON.parse(JSON.stringify(o, (k, v) => (k.startsWith('@odata.') && k !== '@odata.type' ? undefined : v)));
const one = async (c, url) => { const l = await c.list(url); if (l.value === null) throw new Refused(`GET ${url.split('?')[0]} -> ${l.status} ${l.code}`); return l.value; };
const byName = async (c, url, name) => (await one(c, url)).filter((x) => x.displayName === name);
const groupTarget = (gid) => ({ '@odata.type': '#microsoft.graph.groupAssignmentTarget', groupId: gid });

async function pilotObjects(c) {
  const users = await one(c, `/users?$filter=userPrincipalName eq '${UPN}'&$select=id,userPrincipalName,usageLocation,accountEnabled`);
  const groups = await byName(c, `/groups?$filter=displayName eq '${GROUP}'&$select=id,displayName,securityEnabled,mailEnabled`, GROUP);
  return { user: users[0] ?? null, group: groups[0] ?? null, users: users.length, groups: groups.length };
}

const modes = {
  async snapshot() {
    const c = await buildClient();
    const ca = await one(c, '/identity/conditionalAccess/policies');
    for (const p of ca) out({ caPolicy: strip(p) });
    const tap = await c.call('GET', '/policies/authenticationMethodsPolicy/authenticationMethodConfigurations/TemporaryAccessPass');
    out({ tap: { status: tap.status, state: tap.json?.state ?? null, includeTargets: tap.json?.includeTargets ?? null, isUsableOnce: tap.json?.isUsableOnce ?? null } });
    const skus = await one(c, '/subscribedSkus?$select=skuId,skuPartNumber,prepaidUnits,consumedUnits');
    out({ skus: skus.map((s) => ({ sku: s.skuPartNumber, skuId: s.skuId, enabled: s.prepaidUnits?.enabled, consumed: s.consumedUnits })) });
    out({ pilotObjects: await pilotObjects(c) });
    out({ step: 'done', mode: 'snapshot', written: 0 });
    return 0;
  },

  async preflight() {
    const c = await buildClient();
    const { clientAssertion } = await import('/app/infra/devtenant/lib/app-auth.ts');
    let key = pilotKey();
    const s = await PA.pilotSignIn({ fetchFn: fetch, clientAssertion, buildGet: (p) => c.call('GET', p), pilotAppId: PILOT_APP_ID, key, now: new Date() });
    key = null;
    out({ step: 'preflight', F1: 'ok', F2: 'no directory role, no group', F3: 'oid is the pilot SP', oid: s.oid, roles: s.roles, written: 0 });
    return 0;
  },

  async job2a() {
    const c = await buildClient();
    const skus = await one(c, '/subscribedSkus');
    const k = skus.find((s) => s.skuPartNumber === SKU);
    if (!k) { out({ job: '2a', sku: SKU, present: false }); return 0; }
    const plans = (k.servicePlans ?? []).map((p) => ({ name: p.servicePlanName, status: p.provisioningStatus }));
    const has = (re) => plans.filter((p) => re.test(p.name));
    out({ job: '2a', sku: SKU, planCount: plans.length,
      intune: has(/^INTUNE/), entraP1P2: has(/^AAD_PREMIUM/),
      defenderForEndpoint: has(/^(MDATP|WINDEFATP|MDE_LITE|MDE_SMB|DEFENDER_ENDPOINT)/),
      globalSecureAccess: has(/(ENTRA_INTERNET|ENTRA_PRIVATE|INTERNET_ACCESS|PRIVATE_ACCESS|GSA)/) });
    return 0;
  },

  async job2b() {
    const c = await pilotClient();
    const g = async (url) => c.call('GET', url);
    const apns = await g('/deviceManagement/applePushNotificationCertificate');
    out({ job: '2b', what: 'applePushNotificationCertificate', status: apns.status, code: apns.code,
      present: apns.status === 200 && Boolean(apns.json?.appleIdentifier || apns.json?.topicIdentifier),
      appleIdSet: Boolean(apns.json?.appleIdentifier), expirationDateTime: apns.json?.expirationDateTime ?? null,
      valid: apns.status === 200 && apns.json?.expirationDateTime ? new Date(apns.json.expirationDateTime) > new Date() : false });
    const dm = await g(`${GB}/deviceManagement?$select=intuneAccountId,subscriptionState,deviceProtectionOverview`);
    out({ job: '2b', what: 'deviceManagement', status: dm.status, code: dm.code, subscriptionState: dm.json?.subscriptionState ?? null });
    const ec = await c.list('/deviceManagement/deviceEnrollmentConfigurations');
    out({ job: '2b', what: 'enrollmentConfigurations', status: ec.status, code: ec.code,
      items: (ec.value ?? []).map((x) => ({ type: x['@odata.type'], name: x.displayName, priority: x.priority,
        iosPersonal: x.iosRestriction?.personalDeviceEnrollmentBlocked === undefined ? null : !x.iosRestriction.personalDeviceEnrollmentBlocked,
        iosAllowed: x.iosRestriction?.platformBlocked === undefined ? null : !x.iosRestriction.platformBlocked })) });
    for (const [what, url] of [['appleUserInitiatedEnrollmentProfiles', `${GB}/deviceManagement/appleUserInitiatedEnrollmentProfiles`],
      ['compliancePolicies', '/deviceManagement/deviceCompliancePolicies?$select=id,displayName'],
      ['configurationProfiles', '/deviceManagement/deviceConfigurations?$select=id,displayName'],
      ['mtdConnectors', '/deviceManagement/mobileThreatDefenseConnectors']]) {
      const l = await c.list(url);
      out({ job: '2b', what, status: l.status, code: l.code, count: l.value?.length ?? null,
        items: (l.value ?? []).map((x) => ({ type: x['@odata.type'] ?? null, name: x.displayName ?? null, id: x.id, state: x.partnerState ?? undefined, ios: x.iosEnabled ?? undefined })) });
    }
    return 0;
  },

  async job3() {
    const c = await buildClient();
    const skus = await one(c, '/subscribedSkus?$select=skuId,skuPartNumber,prepaidUnits,consumedUnits');
    const sku = skus.find((s) => s.skuPartNumber === SKU);
    if (!sku) throw new Refused(`${SKU} not in the tenant`);
    let { user, group } = await pilotObjects(c);
    if (!user && (sku.prepaidUnits?.enabled ?? 0) - (sku.consumedUnits ?? 0) < 1) throw new Refused(`${SKU}: no free licence`);
    // user (random password, never printed or stored: sign-in is by a TAP issued at run time)
    if (!user) {
      const r = await c.post('/users', { accountEnabled: true, displayName: 'PP E2E iOS web 1', mailNickname: 'pp-e2e-ios-web-1', userPrincipalName: UPN,
        usageLocation: 'NL', passwordProfile: { forceChangePasswordNextSignIn: true, password: randomBytes(24).toString('base64url') + 'aA1!' } }, 'user', [201]);
      if (r.status !== 201) throw new Refused('user not created');
      user = { id: r.json.id };
    } else out({ step: 'reuse', what: 'user', id: user.id });
    if (!group) {
      const r = await c.post('/groups', { displayName: GROUP, mailEnabled: false, mailNickname: 'pp-ios-web-pilot', securityEnabled: true,
        description: 'chg-2026-11-19-005 iOS web-enrollment pilot (team test data); removed in the plan clean-up' }, 'group', [201]);
      if (r.status !== 201) throw new Refused('group not created');
      group = { id: r.json.id };
    } else out({ step: 'reuse', what: 'group', id: group.id });
    const mem = await one(c, `/groups/${group.id}/members?$select=id`);
    if (!mem.some((m) => m.id === user.id)) await c.post(`/groups/${group.id}/members/$ref`, { '@odata.id': `${GV}/directoryObjects/${user.id}` }, 'group member', [204]);
    const lic = await c.call('GET', `/users/${user.id}/licenseDetails`);
    if (!(lic.json?.value ?? []).some((l) => l.skuId === sku.skuId)) await c.post(`/users/${user.id}/assignLicense`, { addLicenses: [{ skuId: sku.skuId, disabledPlans: [] }], removeLicenses: [] }, 'licence', [200]);
    // TAP policy: add the group to includeTargets (keep every existing target)
    const tapUrl = '/policies/authenticationMethodsPolicy/authenticationMethodConfigurations/TemporaryAccessPass';
    const tap = await c.call('GET', tapUrl);
    if (tap.status !== 200) throw new Refused(`TAP config -> ${tap.status}`);
    const targets = tap.json.includeTargets ?? [];
    if (!targets.some((t) => t.id === group.id)) {
      const r = await c.call('PATCH', tapUrl, { '@odata.type': '#microsoft.graph.temporaryAccessPassAuthenticationMethodConfiguration',
        includeTargets: [...targets.map((t) => ({ targetType: t.targetType, id: t.id, isRegistrationRequired: t.isRegistrationRequired ?? false })),
          { targetType: 'group', id: group.id, isRegistrationRequired: false }] });
      out({ step: 'write', what: 'TAP includeTargets + pilot group', status: r.status, code: r.code, before: targets.map((t) => t.id) });
    }
    // read-back (3 good reads, lag)
    let good = 0, last = null;
    for (let i = 0; i < 12 && good < 3; i++) {
      if (i) await sleep(5000);
      const m = await one(c, `/groups/${group.id}/members?$select=id`);
      const l = await c.call('GET', `/users/${user.id}/licenseDetails`);
      const t = await c.call('GET', tapUrl);
      last = { member: m.some((x) => x.id === user.id), licence: (l.json?.value ?? []).some((x) => x.skuId === sku.skuId),
        tapTarget: (t.json?.includeTargets ?? []).some((x) => x.id === group.id), tapState: t.json?.state ?? null,
        tapTargetsKept: targets.every((x) => (t.json?.includeTargets ?? []).some((y) => y.id === x.id)) };
      good = last.member && last.licence && last.tapTarget && last.tapTargetsKept ? good + 1 : 0;
    }
    out({ job: '3', userId: user.id, upn: UPN, groupId: group.id, readBack: last, ok: good >= 3 });
    return good >= 3 ? 0 : 6;
  },

  async job2c() {
    const c = await buildClient();
    const { user, group } = await pilotObjects(c);
    if (!user || !group) throw new Refused('run job3 first');
    const memberOf = (await one(c, `/users/${user.id}/transitiveMemberOf?$select=id`)).map((x) => x.id);
    const ca = await one(c, '/identity/conditionalAccess/policies');
    for (const p of ca) {
      const u = p.conditions?.users ?? {};
      const inc = (u.includeUsers ?? []).includes('All') || (u.includeUsers ?? []).includes(user.id) || (u.includeGroups ?? []).some((g) => memberOf.includes(g));
      const exc = (u.excludeUsers ?? []).includes(user.id) || (u.excludeGroups ?? []).some((g) => memberOf.includes(g));
      out({ job: '2c', static: { id: p.id, name: p.displayName, state: p.state, userInScope: inc && !exc, roles: (u.includeRoles ?? []).length } });
    }
    const body = { signInIdentity: { '@odata.type': '#microsoft.graph.userSignIn', userId: user.id },
      signInContext: { '@odata.type': '#microsoft.graph.applicationContext', includeApplications: ['Office365'] },
      signInConditions: { devicePlatform: 'iOS', clientAppType: 'mobileAppsAndDesktopClients' }, appliedPoliciesOnly: false };
    const r = await c.call('POST', `${GB}/identity/conditionalAccess/evaluate`, body);
    out({ job: '2c', whatIf: { status: r.status, code: r.code,
      policies: (r.json?.value ?? []).map((x) => ({ id: x.id, name: x.displayName, state: x.state, policyApplies: x.policyApplies ?? null, analysisReasons: x.analysisReasons ?? null })) } });
    return 0;
  },

  async job3b(args) {
    const ids = String(args.policies ?? '').split(',').filter(Boolean);
    if (!ids.length || !ids.every((i) => GUID.test(i))) throw new Refused('job3b needs --policies <id,id> from job2c');
    const c = await buildClient();
    const { user, group } = await pilotObjects(c);
    if (!group || !user) throw new Refused('run job3 first');
    let ok = true;
    for (const id of ids) {
      // Argus T1: the pilot group holds exactly the pilot user, checked right before every PATCH.
      const mem = (await one(c, `/groups/${group.id}/members?$select=id`)).map((m) => m.id);
      out({ job: '3b', t1Members: mem });
      if (mem.length !== 1 || mem[0] !== user.id) throw new Refused('T1: the pilot group does not hold exactly the pilot user');
      const url = `/identity/conditionalAccess/policies/${id}`;
      const p = await c.call('GET', url);
      if (p.status !== 200) throw new Refused(`${id} -> ${p.status}`);
      if (p.json.state !== 'enabled') { out({ job: '3b', id, skipped: `state ${p.json.state}` }); continue; }
      const users = strip(p.json.conditions.users);
      if (!(users.excludeGroups ?? []).includes(group.id)) {
        const next = { ...users, excludeGroups: [...(users.excludeGroups ?? []), group.id] };
        const w = await c.call('PATCH', url, { conditions: { users: next } });
        out({ step: 'write', what: 'CA exclude pilot group', id, name: p.json.displayName, status: w.status, code: w.code });
      }
      let good = 0, same = false;
      for (let i = 0; i < 12 && good < 2; i++) {
        if (i) await sleep(5000);
        const b = await c.call('GET', url);
        const bu = strip(b.json?.conditions?.users ?? {});
        const { excludeGroups: eb = [], ...restB } = bu; const { excludeGroups: ea = [], ...restA } = users;
        same = JSON.stringify(restB) === JSON.stringify(restA) && JSON.stringify(strip({ ...b.json, conditions: { ...b.json.conditions, users: null }, modifiedDateTime: null }))
          === JSON.stringify(strip({ ...p.json, conditions: { ...p.json.conditions, users: null }, modifiedDateTime: null }));
        good = eb.includes(group.id) && ea.every((g) => eb.includes(g)) && eb.length === ea.length + (ea.includes(group.id) ? 0 : 1) && same ? good + 1 : 0;
      }
      out({ job: '3b', id, name: p.json.displayName, excluded: good >= 2, restUnchanged: same });
      ok = ok && good >= 2;
    }
    return ok ? 0 : 6;
  },

  async job5() {
    const b = await pilotClient();
    const gid = (await pilotGroupId(b));
    const res = {};
    // 5a SSO app extension (Microsoft Entra ID type)
    res.sso = await ensure(b, '/deviceManagement/deviceConfigurations', `${PFX} SSO extension`, {
      '@odata.type': '#microsoft.graph.iosDeviceFeaturesConfiguration', displayName: `${PFX} SSO extension`,
      description: 'chg-2026-11-19-005',
      singleSignOnExtension: { '@odata.type': '#microsoft.graph.iosAzureAdSingleSignOnExtension', bundleIdAccessControlList: [], enableSharedDeviceMode: false,
        configurations: [
          { '@odata.type': '#microsoft.graph.keyStringValuePair', key: 'device_registration', value: '{{DEVICEREGISTRATION}}' },
          { '@odata.type': '#microsoft.graph.keyIntegerValuePair', key: 'browser_sso_interaction_enabled', value: 1 }] } },
      (id) => b.post(`/deviceManagement/deviceConfigurations/${id}/assign`, { assignments: [{ target: groupTarget(gid) }] }, 'assign SSO extension'),
      (id) => b.call('GET', `/deviceManagement/deviceConfigurations/${id}/assignments`));
    // 5b Microsoft Authenticator, required
    res.authenticator = await storeApp(b, gid, 'Microsoft Authenticator', 'Microsoft Corporation', 'https://apps.apple.com/app/id983156458', 'com.microsoft.azureauthenticator');
    // 5c enrollment type profile: web based device enrollment
    res.enrollmentProfile = await ensure(b, `${GB}/deviceManagement/appleUserInitiatedEnrollmentProfiles`, `${PFX} web enrollment`, {
      displayName: `${PFX} web enrollment`, description: 'chg-2026-11-19-005', platform: 'iOS', defaultEnrollmentType: 'webDeviceEnrollment',
      availableEnrollmentTypeOptions: [] },
      (id) => b.post(`${GB}/deviceManagement/appleUserInitiatedEnrollmentProfiles/${id}/assignments`, { target: groupTarget(gid) }, 'assign enrollment profile'),
      (id) => b.call('GET', `${GB}/deviceManagement/appleUserInitiatedEnrollmentProfiles/${id}/assignments`));
    // 5d compliance: min OS 17.0, no jailbreak, passcode, noncompliant immediately
    res.compliance = await ensure(b, '/deviceManagement/deviceCompliancePolicies', `${PFX} iOS compliance`, {
      '@odata.type': '#microsoft.graph.iosCompliancePolicy', displayName: `${PFX} iOS compliance`, description: 'chg-2026-11-19-005',
      osMinimumVersion: '17.0', securityBlockJailbrokenDevices: true, passcodeRequired: true,
      scheduledActionsForRule: [{ ruleName: 'PasswordRequired', scheduledActionConfigurations: [{ actionType: 'block', gracePeriodHours: 0, notificationTemplateId: '', notificationMessageCCList: [] }] }] },
      (id) => b.post(`/deviceManagement/deviceCompliancePolicies/${id}/assign`, { assignments: [{ target: groupTarget(gid) }] }, 'assign compliance'),
      (id) => b.call('GET', `/deviceManagement/deviceCompliancePolicies/${id}/assignments`));
    res.serial = 'not imported: the test iPhone serial is not known yet (5e waits for the device)';
    out({ job: '5', ...res });
    return Object.values(res).every((r) => typeof r === 'string' || r.ok) ? 0 : 6;
  },

  async job6() {
    const c = await buildClient();
    const { group } = await pilotObjects(c);
    if (!group) throw new Refused('run job3 first');
    const base = (name, extra) => ({ displayName: name, state: 'enabledForReportingButNotEnforced',
      conditions: { users: { includeGroups: [group.id], includeUsers: [], excludeUsers: [], excludeGroups: [], includeRoles: [], excludeRoles: [] },
        applications: { includeApplications: ['Office365'] }, clientAppTypes: ['all'], ...(extra.conditions ?? {}) },
      grantControls: extra.grantControls });
    const want = [
      base(`${PFX} O365 require compliant`, { grantControls: { operator: 'OR', builtInControls: ['compliantDevice'] } }),
      base(`${PFX} O365 block non-company`, { grantControls: { operator: 'OR', builtInControls: ['block'] },
        conditions: { devices: { deviceFilter: { mode: 'exclude', rule: 'device.deviceOwnership -eq "Company"' } } } }),
    ];
    const ca = await one(c, '/identity/conditionalAccess/policies');
    let ok = true;
    for (const w of want) {
      let p = ca.find((x) => x.displayName === w.displayName);
      if (!p) { const r = await c.post('/identity/conditionalAccess/policies', w, `CA ${w.displayName}`, [201]); if (r.status !== 201) { ok = false; continue; } p = r.json; }
      else out({ step: 'reuse', what: 'CA policy', id: p.id });
      let good = 0, last = null;
      for (let i = 0; i < 12 && good < 2; i++) {
        if (i) await sleep(5000);
        const g = await c.call('GET', `/identity/conditionalAccess/policies/${p.id}`);
        const u = g.json?.conditions?.users ?? {};
        last = { status: g.status, state: g.json?.state ?? null, includeGroups: u.includeGroups ?? null, includeUsers: u.includeUsers ?? null,
          grant: g.json?.grantControls?.builtInControls ?? null, deviceFilter: g.json?.conditions?.devices?.deviceFilter ?? null };
        good = g.status === 200 && last.state === 'enabledForReportingButNotEnforced' && JSON.stringify(last.includeGroups) === JSON.stringify([group.id])
          && (last.includeUsers ?? []).length === 0 ? good + 1 : 0;
      }
      out({ job: '6', id: p.id, name: w.displayName, readBack: last, ok: good >= 2 });
      ok = ok && good >= 2;
    }
    return ok ? 0 : 6;
  },

  async job7() {
    const b = await pilotClient();
    const gid = await pilotGroupId(b);
    const app = await storeApp(b, gid, 'Zscaler Client Connector', 'Zscaler inc', 'https://apps.apple.com/app/id1216875274', 'com.zscaler.zscaler');
    let cfg = { ok: false };
    if (app.ok) {
      cfg = await ensure(b, '/deviceAppManagement/mobileAppConfigurations', `${PFX} Zscaler app config`, {
        '@odata.type': '#microsoft.graph.iosMobileAppConfiguration', displayName: `${PFX} Zscaler app config`, description: 'chg-2026-11-19-005 placeholders only; no on-demand VPN rule',
        targetedMobileApps: [app.id],
        settings: [
          { appConfigKey: 'userDomain', appConfigKeyType: 'stringType', appConfigKeyValue: 'placeholder.invalid' },
          { appConfigKey: 'cloudName', appConfigKeyType: 'stringType', appConfigKeyValue: 'placeholder' },
          { appConfigKey: 'deviceToken', appConfigKeyType: 'stringType', appConfigKeyValue: 'placeholder' }] },
        (id) => b.post(`/deviceAppManagement/mobileAppConfigurations/${id}/assign`, { assignments: [{ target: groupTarget(gid) }] }, 'assign Zscaler app config'),
        (id) => b.call('GET', `/deviceAppManagement/mobileAppConfigurations/${id}/assignments`));
    }
    out({ job: '7', zscalerApp: app, appConfig: cfg, job7b: 'not run: no Defender for Endpoint plan in the tenant (job 2a)' });
    return app.ok && cfg.ok ? 0 : 6;
  },
};

// Clean-up (plan section 3, Argus T3). Intune objects can only be removed with the PILOT token (the build app holds no
// Intune right), so cleanup-intune must run before the pilot certificate ends (2026-11-20T10:18:42Z). Only objects whose
// displayName starts with PFX are touched; each delete is read back as gone (three spaced reads).
const INTUNE = [
  ['deviceConfigurations', '/deviceManagement/deviceConfigurations'],
  ['deviceCompliancePolicies', '/deviceManagement/deviceCompliancePolicies'],
  ['mobileAppConfigurations', '/deviceAppManagement/mobileAppConfigurations'],
  ['mobileApps', `${GB}/deviceAppManagement/mobileApps`],
  ['appleUserInitiatedEnrollmentProfiles', `${GB}/deviceManagement/appleUserInitiatedEnrollmentProfiles`],
];
async function deleteGone(c, url, label) {
  const d = await c.call('DELETE', url);
  out({ step: 'write', what: `DELETE ${label}`, status: d.status, code: d.code });
  let quiet = 0;
  for (let i = 0; i < 12 && quiet < 3; i++) { await sleep(5000); const g = await c.call('GET', url); quiet = g.status === 404 ? quiet + 1 : 0; }
  return { label, deleteStatus: d.status, gone: quiet >= 3 };
}
modes['cleanup-intune'] = async (args) => {
  // Argus K1: --expect-ids = every Intune id the create jobs reported; each must come back removed and gone.
  const want = String(args['expect-ids'] ?? '').split(',').filter(Boolean);
  if (!want.length || !want.every((i) => GUID.test(i))) throw new Refused('cleanup-intune needs --expect-ids <ids from jobs 5/7>');
  const c = await pilotClient();
  const res = [];
  for (const [what, coll] of INTUNE) {
    const l = await c.list(`${coll}?$select=id,displayName`);
    if (l.value === null) { res.push({ what, ok: false, list: l.status }); continue; }
    for (const x of l.value.filter((v) => String(v.displayName ?? '').startsWith(PFX))) res.push({ what, id: x.id, name: x.displayName, ...(await deleteGone(c, `${coll}/${x.id}`, `${what} ${x.displayName}`)) });
  }
  const missing = want.filter((id) => !res.some((r) => r.id === id && r.gone === true));
  const ok = res.length > 0 && res.every((r) => r.gone === true) && missing.length === 0;   // Argus F-1/K1
  out({ job: 'cleanup-intune', removed: res, missing, ok });
  return ok ? 0 : 6;
};
modes['cleanup-entra'] = async (args) => {
  // --tap-before <id,id,...> : the TAP includeTargets of snapshot 01; the result must equal it exactly (Argus T3).
  const before = String(args['tap-before'] ?? '').split(',').filter(Boolean);
  if (!before.length || !before.every((i) => GUID.test(i))) throw new Refused('cleanup-entra needs --tap-before <ids from snapshot 01>');
  const c = await buildClient();
  const { user, group } = await pilotObjects(c);
  const res = {};
  const ca = await one(c, '/identity/conditionalAccess/policies');
  res.caPolicies = [];
  for (const p of ca.filter((x) => String(x.displayName).startsWith(PFX))) res.caPolicies.push(await deleteGone(c, `/identity/conditionalAccess/policies/${p.id}`, `CA ${p.displayName}`));
  res.excludeGroupsLeft = group ? ca.filter((p) => (p.conditions?.users?.excludeGroups ?? []).includes(group.id)).map((p) => p.id) : [];
  const tapUrl = '/policies/authenticationMethodsPolicy/authenticationMethodConfigurations/TemporaryAccessPass';
  const tap = await c.call('GET', tapUrl);
  if (tap.status !== 200) throw new Refused(`TAP config -> ${tap.status}`);
  const now = tap.json.includeTargets ?? [];
  if (group && now.some((t) => t.id === group.id)) {
    const w = await c.call('PATCH', tapUrl, { '@odata.type': '#microsoft.graph.temporaryAccessPassAuthenticationMethodConfiguration',
      includeTargets: now.filter((t) => t.id !== group.id).map((t) => ({ targetType: t.targetType, id: t.id, isRegistrationRequired: t.isRegistrationRequired ?? false })) });
    out({ step: 'write', what: 'TAP includeTargets - pilot group', status: w.status, code: w.code });
  }
  let good = 0, ids = [];
  for (let i = 0; i < 12 && good < 3; i++) { if (i) await sleep(5000); ids = ((await c.call('GET', tapUrl)).json?.includeTargets ?? []).map((t) => t.id).sort(); good = JSON.stringify(ids) === JSON.stringify([...before].sort()) ? good + 1 : 0; }
  res.tapEqualsSnapshot = good >= 3;
  const purgeOne = async (id, label) => {
    const r = await deleteGone(c, `/directoryObjects/${id}`, label);
    let purged = false, quiet = 0;
    for (let i = 0; i < 36 && !(purged && quiet >= 3); i++) {
      if (i) await sleep(5000);
      const di = await c.call('GET', `/directory/deletedItems/${id}`);
      if (di.status === 200) { const p = await c.call('DELETE', `/directory/deletedItems/${id}`); out({ step: 'write', what: `purge ${label}`, status: p.status, code: p.code }); if (p.status === 204) purged = true; quiet = 0; continue; }
      quiet = di.status === 404 ? quiet + 1 : 0;
    }
    return { ...r, purged, gone: r.gone && purged && quiet >= 3 };
  };
  if (res.excludeGroupsLeft.length) throw new Refused(`pilot group still excluded in ${res.excludeGroupsLeft.join(',')}: not deleted`);
  res.user = user ? await purgeOne(user.id, 'user pp-e2e-ios-web-1') : 'absent';
  res.group = group ? await purgeOne(group.id, `group ${GROUP}`) : 'absent';
  // Argus F-3/K4: an absent user or group is no proof of a purge.
  const ok = res.caPolicies.length === 2 && res.caPolicies.every((r) => r.gone) && res.tapEqualsSnapshot && res.user !== 'absent' && res.user.gone && res.group !== 'absent' && res.group.gone;
  out({ job: 'cleanup-entra', ...res, ok });
  return ok ? 0 : 6;
};

/** The pilot token has no Group.Read: the group id comes from the job3 RESULT via env PILOT_GROUP_ID, checked as a GUID. */
async function pilotGroupId() {
  const g = String(process.env.PILOT_GROUP_ID ?? '');
  if (!GUID.test(g)) throw new Refused('PILOT_GROUP_ID (from job3) missing');
  return g;
}

/** Create-or-reuse by exact displayName, assign to the pilot group, read the assignment back (only that group). */
async function ensure(c, collection, name, body, assign, readAssignments) {
  const listUrl = `${collection}?$filter=displayName eq '${name.replace(/'/g, "''")}'&$select=id,displayName`;
  let l = await c.list(listUrl);
  if (l.value === null) l = { value: (await c.list(collection)).value?.filter((x) => x.displayName === name) ?? null, status: l.status };
  if (l.value === null) return { ok: false, reason: `list ${collection.split('/').pop()} -> ${l.status}` };
  if (l.value.length > 1) return { ok: false, reason: `${l.value.length} objects named ${name}` };
  let id = l.value[0]?.id ?? null;
  if (!id) { const r = await c.post(collection, body, name, [201]); if (r.status !== 201) return { ok: false, status: r.status, code: r.code }; id = r.json.id; }
  else out({ step: 'reuse', what: name, id });
  let a = await readAssignments(id);
  // Argus F-3: exactly one include target on the pilot group; a store app must be 'required'.
  const only = (v) => Array.isArray(v) && v.length === 1 && v[0]?.target?.groupId === process.env.PILOT_GROUP_ID
    && v[0]?.target?.['@odata.type'] === '#microsoft.graph.groupAssignmentTarget' && (v[0]?.intent === undefined || v[0].intent === 'required');
  if (!only(a.json?.value)) {
    if ((a.json?.value ?? []).length) return { ok: false, id, reason: 'assigned to something other than the pilot group only: not touched' };
    await assign(id);
  }
  let good = 0;
  for (let i = 0; i < 12 && good < 2; i++) { if (i) await sleep(5000); a = await readAssignments(id); good = only(a.json?.value) ? good + 1 : 0; }
  return { ok: good >= 2, id, assignedToPilotGroupOnly: good >= 2,
    assignments: (a.json?.value ?? []).map((x) => ({ targetType: x.target?.['@odata.type'] ?? null, groupId: x.target?.groupId ?? null, intent: x.intent ?? null })) };
}

async function storeApp(c, gid, name, publisher, url, bundleId) {
  const full = `${PFX} ${name}`;
  return ensure(c, `${GB}/deviceAppManagement/mobileApps`, full, {
    '@odata.type': '#microsoft.graph.iosStoreApp', displayName: full, description: `chg-2026-11-19-005 ${name} (required, pilot group only)`, publisher,
    appStoreUrl: url, bundleId, applicableDeviceType: { iPad: false, iPhoneAndIPod: true },
    minimumSupportedOperatingSystem: { v17_0: true } },
    (id) => c.post(`${GB}/deviceAppManagement/mobileApps/${id}/assign`, { mobileAppAssignments: [{ '@odata.type': '#microsoft.graph.mobileAppAssignment', intent: 'required', target: groupTarget(gid) }] }, `assign ${name}`),
    (id) => c.call('GET', `${GB}/deviceAppManagement/mobileApps/${id}/assignments`));
}

const argv = process.argv.slice(2);
const mode = argv[0];
const args = {};
for (let i = 1; i < argv.length; i += 2) { if (!argv[i]?.startsWith('--') || argv[i + 1] === undefined) { out({ refused: `bad argument ${argv[i]}` }); process.exit(2); } args[argv[i].slice(2)] = argv[i + 1]; }
if (!modes[mode]) { out({ refused: `usage: ${Object.keys(modes).join(' | ')}` }); process.exit(2); }
modes[mode](args).then((rc) => process.exit(rc), (e) => {
  out({ [wrote ? 'failed' : 'refused']: e instanceof Refused ? e.message : `error: ${e?.message ?? e}`, cause: e?.cause?.code ?? null, wrote });
  process.exit(wrote ? 6 : 2);
});
