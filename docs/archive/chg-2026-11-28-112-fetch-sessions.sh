#!/usr/bin/env bash
# chg-2026-11-28-112 (Argus C7): copy the two Open WebUI session tokens to the Mini for the screen tests, through the
# get-only ServiceAccount family-ai/teamtest-reader with a token of at most 1 h. No password ever reaches the Mini.
#   chg-2026-11-28-112-fetch-sessions.sh            -> ~/.config/family-ai-eval/schermtest-sessies.json (0600)
# Prints only whether each token is present and its exp; never a token.
set -euo pipefail
OUT="${HOME:?}/.config/family-ai-eval/schermtest-sessies.json"
mkdir -p "$(dirname "$OUT")"; chmod 700 "$(dirname "$OUT")"
RT="$(kubectl -n family-ai create token teamtest-reader --duration=1h)"
umask 077
for k in v k; do
  kubectl --token="$RT" -n family-ai get secret "teamtest-session-$k" -o json
done | /usr/bin/python3 -I -c '
import base64, json, os, sys
dec = json.JSONDecoder(); s = sys.stdin.read(); i = 0; out = {}
while i < len(s):
    while i < len(s) and s[i].isspace(): i += 1
    if i >= len(s): break
    o, i = dec.raw_decode(s, i)
    d = o.get("data") or {}
    k = o["metadata"]["name"].rsplit("-", 1)[1]
    out["teamtest-" + k] = {f: base64.b64decode(d[f]).decode() for f in ("token", "minted_at", "exp_utc") if f in d}
    print("teamtest-" + k, "token present:", bool(out["teamtest-" + k].get("token")), "exp_utc:", out["teamtest-" + k].get("exp_utc"))
p = sys.argv[1]; tmp = p + ".new"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f: json.dump(out, f)
os.replace(tmp, p)' "$OUT"
stat -f '%Lp %N' "$OUT"
