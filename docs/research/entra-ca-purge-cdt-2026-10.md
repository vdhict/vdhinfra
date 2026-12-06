# Entra: purging soft-deleted Conditional Access policies app-only ("CDT token is required")

## Question
Why does an app-only service principal (Policy.ReadWrite.ConditionalAccess + Policy.Read.All, no directory role) get `403 AccessDenied: CDT token is required for API: 'Delete Policy' in App: a3dfc3c6-…` when it purges soft-deleted CA policies, and which purge route does work?

## TL;DR
- **"CDT token" is not documented anywhere I could fetch.** I found no definition on learn.microsoft.com, in the Graph docs or on the web. Any expansion of the acronym is a guess.
- **The app is "Microsoft Azure AD Identity Protection"**, a Microsoft first-party app. Source: a community-maintained list, not Microsoft docs. The error comes from that backend, not from Graph's own permission check.
- **The docs never clearly say app-only is supported for purge.** The purge page is beta-only and its CA permission table looks copy-pasted from the cross-tenant section. The sibling *restore* API says outright "Application: Not supported." Our 9× 403 fits a purge that works only for a signed-in admin.
- **Doing nothing is a documented way out.** Soft-deleted CA policies are permanently deleted automatically after **30 days**.
- **Recommended:** let the 30 days run out, or purge as a signed-in Conditional Access Administrator (portal or Graph PowerShell). Don't add permissions to the app to force it.

## Findings per question

**1. CDT / app a3dfc3c6.** *Documented:* nothing (searched learn.microsoft.com and the open web, 2026-10-12). *Secondary source (community, live-fetched):* merill/microsoft-info `MicrosoftApps.csv` contains `"a3dfc3c6-2c7d-4f42-aeec-b2877f9bce97","Microsoft Azure AD Identity Protection","f8cdef31-a31e-4b4a-93e4-5f571e91255a","Graph"`. *Inference:* the CA policy store sits behind this first-party service. "CDT" is an internal token that service expects and that Graph does not forward for client-credential calls. To confirm the app name in our own tenant: `GET /servicePrincipals(appId='a3dfc3c6-…')`.

**2. App-only purge?** *Documented, but contradictory:*
- The purge endpoint is `DELETE /beta/identity/conditionalAccess/deletedItems/policies/{id}` (beta only), which returns 204.
- Its CA table is headed "Permissions for restoring conditional access policy objects". It lists **Policy.ReadWrite.CrossTenantAccess** for both Delegated and Application, plus the roles Security Administrator and Conditional Access Administrator. That looks like a doc error.
- Restore (`POST …/deletedItems/policies/{id}/restore`) lists Delegated **and** Application as "Not supported", but still lists the CA Admin and Security Admin roles.
- Soft delete (`DELETE /identity/conditionalAccess/policies/{id}`) is documented for Application with Policy.Read.All **and** Policy.ReadWrite.ConditionalAccess. That is why our soft deletes worked.
- Protected actions: `microsoft.directory/deletedItems/delete` can be protected with an authentication context. The page says it covers "users, Microsoft 365 groups, cloud security groups, and applications", so **not CA policies**. Step-up only works for clients that can handle a claims challenge (admin center, Graph PowerShell, Graph Explorer).

*Inference:* this is **not** a protected-action step-up. A step-up would come back as a claims challenge, not "CDT token required". It looks like a hard requirement for a user-context token, so in practice purge is delegated-only today.

**3. Auto-purge and blocking.**
- *Documented:* "When deleted, you can restore these policies within a 30-day window, after which they are automatically and permanently deleted" (policyDeletableItem). The Recover-from-deletions page says the same and lists CA policies under "All properties maintained".
- *Documented:* deleting an authentication context returns **400** "If authenticationContextClassReference, though unpublished, is used by any Conditional Access policy". It returns **403** if the context is still published (`isAvailable: true`).
- *Not documented:* whether a **soft-deleted** policy counts as "used". *Inference:* likely yes, since soft-deleted policies keep all their properties. Unpublish c1 first, then test the delete. Expect c1 to be blocked until the 30-day purge.
- *Documented:* the tenant limit is **240 policies**, "in any state, including report-only mode, on, or off". The docs don't say whether soft-deleted policies count toward it.
- *Not documented:* name reuse. *Inference:* displayName is not a key, since policies are identified by GUID. Untested.

**4. Documented routes.**
- **Portal:** Entra admin center → Conditional Access → Deleted policies. The fetched page describes **Restore** only (CA Admin), so I could not verify a portal "permanently delete" button from docs.
- **Graph:** the beta DELETE above. The roles are Security Administrator or Conditional Access Administrator.
- **PowerShell:** `Remove-MgBetaIdentityConditionalAccessDeletedItemPolicy -ConditionalAccessPolicyId <id>` (module Microsoft.Graph.Beta.Identity.SignIns), run delegated as a CA Admin.

## Recommendation
For the dev tenant, leave the policies to auto-purge (30 days from `deletedDateTime`) **unless** c1 has to go sooner. If it does, have a human CA Administrator run the PowerShell cmdlet, then unpublish and delete c1. Don't grant Policy.ReadWrite.CrossTenantAccess or a directory role to the SP to chase a doc table that is probably wrong.

## Sources (all fetched 2026-10-12)
- https://learn.microsoft.com/en-us/graph/api/policydeletableitem-delete?view=graph-rest-beta (updated 2026-03-23)
- https://learn.microsoft.com/en-us/graph/api/conditionalaccesspolicy-restore?view=graph-rest-beta (updated 2026-03-23)
- https://learn.microsoft.com/en-us/graph/api/policydeletableitem-list?view=graph-rest-beta (updated 2026-08-27)
- https://learn.microsoft.com/en-us/graph/api/resources/policydeletableitem?view=graph-rest-beta (updated 2025-09-27)
- https://learn.microsoft.com/en-us/graph/api/resources/conditionalaccesspolicy?view=graph-rest-beta (updated 2026-06-20)
- https://learn.microsoft.com/en-us/graph/api/conditionalaccesspolicy-delete?view=graph-rest-beta (updated 2026-03-21)
- https://learn.microsoft.com/en-us/graph/api/authenticationcontextclassreference-delete?view=graph-rest-1.0 (updated 2025-07-23)
- https://learn.microsoft.com/en-us/entra/architecture/recover-from-deletions (updated 2026-06-15)
- https://learn.microsoft.com/en-us/entra/identity/conditional-access/plan-conditional-access (updated 2026-06-01)
- https://learn.microsoft.com/en-us/entra/identity/role-based-access-control/protected-actions-overview (updated 2026-02-19)
- https://raw.githubusercontent.com/merill/microsoft-info/main/_info/MicrosoftApps.csv (community list, secondary)
- Could not verify: any Microsoft definition of "CDT token"; a portal "permanently delete" action for CA policies.
