// Mints a GitHub App installation token for the self-hosted Renovate run (tsk-2026-11-20-933, F1, Argus C2).
// Runs in the initContainer, the ONLY container that mounts the App private key. Writes the token (mode 0600) to
// TOKEN_OUT (an emptyDir, medium Memory) or, if unset, to stdout; never logs it.
// Narrowed at mint time to ONE repository and contents/pull_requests/issues write (+ metadata read, which GitHub
// always adds). No workflows, no actions. The RETURNED permissions and repository list are checked against exactly
// that set and the run fails closed on any difference; the non-secret permissions object is logged as evidence.
// Lifetime 1 h (GitHub fixed), so the Job has a 55 min deadline. Stdlib only, vendor Renovate image, no extra image.
import { createSign } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";

const WANT = { contents: "write", issues: "write", metadata: "read", pull_requests: "write" };

const appId = process.env.GITHUB_APP_ID;
const installationId = process.env.GITHUB_APP_INSTALLATION_ID;
const keyPath = process.env.GITHUB_APP_KEY_PATH || "/secrets/github-app-key.pem";
const repo = process.env.GITHUB_APP_TOKEN_REPO || "vdhinfra";
if (!appId || !installationId) {
  console.error("gh-app-token: GITHUB_APP_ID / GITHUB_APP_INSTALLATION_ID missing");
  process.exit(1);
}

// 1Password text fields can collapse the PEM's newlines; rebuild 64-column lines (same as aiops_exporter.py).
function normalizePem(raw) {
  const m = raw.trim().match(/^(-----BEGIN [A-Z0-9 ]+-----)([\s\S]*?)(-----END [A-Z0-9 ]+-----)\s*$/);
  if (!m) return raw;
  const body = m[2].replace(/\s+/g, "");
  return [m[1], ...body.match(/.{1,64}/g), m[3], ""].join("\n");
}

const b64u = (s) => Buffer.from(s).toString("base64url");
const now = Math.floor(Date.now() / 1000);
const head = b64u(JSON.stringify({ alg: "RS256", typ: "JWT" }));
const claims = b64u(JSON.stringify({ iat: now - 30, exp: now + 540, iss: String(appId) }));
const sig = createSign("RSA-SHA256")
  .update(`${head}.${claims}`)
  .sign(normalizePem(readFileSync(keyPath, "utf8")))
  .toString("base64url");

const res = await fetch(`https://api.github.com/app/installations/${installationId}/access_tokens`, {
  method: "POST",
  headers: {
    Authorization: `Bearer ${head}.${claims}.${sig}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "renovate-selfhost-token",
  },
  body: JSON.stringify({
    repositories: [repo],
    permissions: { contents: "write", pull_requests: "write", issues: "write" },
  }),
});
if (res.status !== 201) {
  console.error(`gh-app-token: token exchange failed, HTTP ${res.status}`);
  process.exit(1);
}
const data = await res.json();
if (!data.token || !data.token.startsWith("ghs_")) {
  console.error("gh-app-token: response carried no installation token");
  process.exit(1);
}
const got = data.permissions || {};
const sortKeys = (o) => JSON.stringify(Object.fromEntries(Object.entries(o).sort()));
const repos = (data.repositories || []).map((r) => r.name);
console.error(`gh-app-token: permissions=${sortKeys(got)} repos=${JSON.stringify(repos)} expires=${data.expires_at}`);
if (sortKeys(got) !== sortKeys(WANT) || repos.length !== 1 || repos[0] !== repo) {
  console.error(`gh-app-token: FAIL CLOSED, token is not exactly ${sortKeys(WANT)} on [${repo}]; not handed out`);
  process.exit(1);
}
if (process.env.TOKEN_OUT) {
  writeFileSync(process.env.TOKEN_OUT, data.token, { mode: 0o600 });
  console.error(`gh-app-token: ok, written to ${process.env.TOKEN_OUT}`);
} else {
  process.stdout.write(data.token);
}
