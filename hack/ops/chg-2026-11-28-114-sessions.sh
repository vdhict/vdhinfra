#!/usr/bin/env bash
# chg-2026-11-28-114 (tsk-2026-11-28-202): Open WebUI sessions for the two team test accounts, <= 24 h, revoked after
# every run (team decision). Replaces the stored-cookie route of chg-112: an OIDC login yields Open WebUI's global
# JWT_EXPIRES_IN (90 d), so the session is minted IN the open-webui pod with Open WebUI's own create_token() and
# expires_delta = 24 h (same pattern as hack/ops/chg-2026-10-20-010-go-session.sh). No password is used or read.
#
#   chg-2026-11-28-114-sessions.sh mint <gate-evidence-file>   re-activate (role user) + mint 24 h, write the session file
#   chg-2026-11-28-114-sessions.sh revoke                      role -> pending for both (every token of them dies at once),
#                                                               blank the tokens in the session file
#   chg-2026-11-28-114-sessions.sh status                      roles, exact groups, file mode and exp (no token)
#
# mint refuses unless the gate evidence file holds the lines "B1-POD PASS" and "ISOLATION PASS" (post-deploy checks,
# hack/ops/chg-2026-11-28-112-check.sh). Users are matched by the EXACT two e-mail addresses, never a suffix.
# Session file: ~/.config/family-ai-eval/schermtest-sessies.json, mode 600,
#   {"volwassen": {"token": "..."}, "kind": {"token": "..."}}  (+ "exp_utc" per entry). Tokens never printed/logged.
# Revoke works because Open WebUI admits only role user/admin (utils/auth.py get_verified_user); JWTs are stateless,
# so the role is the revocation. Runs only from the Mini with the cluster kubeconfig. AGR-109: tests are the gate.
set -euo pipefail
MODE="${1:?mint <gate> | revoke | status}"
NS=family-ai
OUT="${HOME:?}/.config/family-ai-eval/schermtest-sessies.json"
OW=$(kubectl -n $NS get pod -l app.kubernetes.io/name=open-webui -o jsonpath='{.items[0].metadata.name}')
[ -n "$OW" ] || { echo "STOP: no open-webui pod"; exit 2; }
if [ "$MODE" = mint ]; then
  G="${2:?gate evidence file}"
  grep -q '^B1-POD PASS' "$G" && grep -q '^ISOLATION PASS' "$G" || { echo "STOP: gate evidence lacks B1-POD PASS / ISOLATION PASS"; exit 2; }
fi
case "$MODE" in mint|revoke|status) ;; *) echo "usage: $0 mint <gate> | revoke | status"; exit 2;; esac

# In-pod program: python3 -I -B with an explicit path (no cwd on sys.path). Output lines: "S114 <json>" (mint only,
# carries the tokens, consumed by the writer below, never shown) and "I <text>" (counts/booleans, shown).
inpod() {
  kubectl -n $NS exec -i "$OW" -c app -- python3 -I -B - "$1" 2>/dev/null <<'PY'
import json, os, sqlite3, sys, time, urllib.request
from datetime import timedelta
sys.path.insert(0, "/app/backend")
MODE = sys.argv[1]
ACC = {"volwassen": ("teamtest-v@teamtest.invalid", "owui-profiel-test"),
       "kind": ("teamtest-k@teamtest.invalid", "owui-profiel-test-kind")}
db = sqlite3.connect("file:/app/backend/data/webui.db?mode=ro", uri=True)
def one(email):
    r = db.execute("select id, role from user where email = ?", (email,)).fetchall()
    return r[0] if len(r) == 1 else (None, None)
def groups(uid):
    return sorted(n for (n,) in db.execute(
        "select g.name from group_member m join \"group\" g on g.id = m.group_id where m.user_id = ?", (uid,)))
adm = db.execute("select id, role from user where email = ?", (os.environ.get("WEBUI_ADMIN_EMAIL", "").strip(),)).fetchall()
if not (len(adm) == 1 and adm[0][1] == "admin"):
    print("I STOP service admin not found"); sys.exit(2)
from open_webui.utils.auth import create_token
A = create_token({"id": adm[0][0]}, expires_delta=timedelta(minutes=5))
def setrole(uid, role):
    r = urllib.request.Request(f"http://127.0.0.1:8080/api/v1/users/{uid}/update", method="POST",
                               data=json.dumps({"role": role}).encode(),
                               headers={"Authorization": "Bearer " + A, "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=30) as x:
        return x.status
out, rc = {}, 0
for key, (email, grp) in ACC.items():
    uid, role = one(email)
    if uid is None:
        print(f"I {key}: user absent (first login not done)"); rc = 1; continue
    g = groups(uid)
    ok_g = g == [grp]
    print(f"I {key}: role={role} groups_exact_own={ok_g} group_count={len(g)}")
    if MODE == "status":
        continue
    if MODE == "revoke":
        if role != "pending":
            print(f"I {key}: set pending -> {setrole(uid, 'pending')}")
        continue
    if not ok_g or role not in ("user", "pending"):   # C1: never mint for an account with another group or role
        print(f"I {key}: REFUSED (groups/role)"); rc = 1; continue
    if role != "user":
        print(f"I {key}: set user -> {setrole(uid, 'user')}")
    exp = int(time.time()) + 24 * 3600
    out[key] = {"token": create_token({"id": uid}, expires_delta=timedelta(hours=24)),
                "exp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(exp))}
if MODE == "mint" and rc == 0 and set(out) == set(ACC):
    print("S114 " + json.dumps(out))
sys.exit(rc)
PY
}

if [ "$MODE" = mint ]; then
  mkdir -p "$(dirname "$OUT")"; chmod 700 "$(dirname "$OUT")"
  set +e
  inpod mint | /usr/bin/python3 -I -c '
import json, os, sys
p = sys.argv[1]; got = None
for line in sys.stdin:
    if line.startswith("S114 "):
        got = json.loads(line[5:])
    elif line.startswith("I "):
        print(line[2:].rstrip())
if not got:
    print("no sessions minted; file unchanged"); sys.exit(1)
import base64, time
if set(got) != {"volwassen", "kind"}:
    print("wrong account keys; file unchanged"); sys.exit(1)
for k, v in got.items():
    t = v["token"].split(".")
    c = json.loads(base64.urlsafe_b64decode(t[1] + "=" * (-len(t[1]) % 4)))
    left = c["exp"] - time.time()
    if set(c) - {"id", "iat", "exp", "jti"} or not (0 < left <= 24 * 3600 + 60):
        print(k + ": minted token refused (claims or lifetime); file unchanged"); sys.exit(1)
    print(k + ": token present True, exp_utc " + v["exp_utc"] + ", hours left " + str(round(left / 3600, 2)))
tmp = p + ".new"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump(got, f)
os.replace(tmp, p)
os.chmod(p, 0o600)' "$OUT"
  RC=$?; set -e
  [ -f "$OUT" ] && stat -f '%Lp %N' "$OUT"
  exit $RC
fi

inpod "$MODE" | sed -n 's/^I //p'
if [ "$MODE" = revoke ] && [ -f "$OUT" ]; then
  /usr/bin/python3 -I -c '
import json, os, sys, time
p = sys.argv[1]
d = {k: {"token": "", "revoked_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())} for k in ("volwassen", "kind")}
fd = os.open(p + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f: json.dump(d, f)
os.replace(p + ".new", p); os.chmod(p, 0o600)
print("session file: tokens blanked")' "$OUT"
fi
if [ "$MODE" = status ] && [ -f "$OUT" ]; then
  stat -f '%Lp %N' "$OUT"
  /usr/bin/python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); [print(k, "token present", bool(v.get("token")), "exp_utc", v.get("exp_utc"), "revoked_utc", v.get("revoked_utc")) for k, v in d.items()]' "$OUT"
fi
