#!/usr/bin/env bash
# Hermes v0.23.6 bundle delta for ONE profile (tsk-2026-11-13-108): the LIVE bundle plus exactly what the merge of the
# 0.23.6 / Open WebUI 0.14.3 line changed in the render, applied as a 3-way merge per file (live, old render, new render).
#   hack/family-ai/hermes0236-bundle.sh <1|2|3|4|test|test-kind> <old-dist> <new-dist> [report]
# <old-dist>/<new-dist> = bin/render-bundle --modus live --webzoek profiel-1 output at family-ai-cluster 05156f6 / the
# merged main. Render profile: 1,4,test -> profiel-1; 2 -> profiel-2; 3,test-kind -> profiel-3.
# A file that live changed AND the merge changed is merged with git merge-file; a conflict stops the run (names only).
# A file that the merge ADDS is added only when live has the same plugin directory. "report": names only, no build.
# build-bundle.sh then checks the result (vangnet-uit guard, ALLOW_BUNDLE_CHANGE = exactly the changed names).
# Reversible: git revert of the commit. Prints counts and file names only.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
N="${1:-}"; OLD="${2:-}"; NEW="${3:-}"; MODE="${4:-build}"
case "$N" in 1|2|3|4|test|test-kind) ;; *) die "usage: $0 <1|2|3|4|test|test-kind> <old-dist> <new-dist> [report]";; esac
case "$N" in 1|4|test) R=1;; 2) R=2;; 3|test-kind) R=3;; esac
[ -d "$OLD/profiel-$R" ] && [ -d "$NEW/profiel-$R" ] || die "no render profiel-$R in $OLD or $NEW"
ROOT="$(git rev-parse --show-toplevel)"
LIVE="$ROOT/kubernetes/main/apps/family-ai/hermes/profiel-$N/bundle.sops.yaml"; [ -f "$LIVE" ] || die "no live bundle for profiel-$N"
umask 077
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/deliv/profiel-$N" "$TMP/live"
sops -d --output-type json "$LIVE" | python3 -I -c '
import sys, json, base64, io, tarfile
t = tarfile.open(fileobj=io.BytesIO(base64.b64decode(json.load(sys.stdin)["data"]["bundle.tar.gz"])))
t.extractall(sys.argv[1], filter="data")' "$TMP/live" || die "cannot read the live bundle"
cp -R "$TMP/live/." "$TMP/deliv/profiel-$N/"; rm -f "$TMP/deliv/profiel-$N/SHA256SUMS"
O="$OLD/profiel-$R"; W="$NEW/profiel-$R"; D="$TMP/deliv/profiel-$N"
changed=""; conflicts=0
files=$( (cd "$O" && find . -type f; cd "$W" && find . -type f) | sed 's|^\./||' | LC_ALL=C sort -u)
while IFS= read -r f; do
  if [ -f "$O/$f" ] && [ -f "$W/$f" ]; then cmp -s "$O/$f" "$W/$f" && continue
  elif [ ! -f "$O/$f" ] && [ ! -f "$W/$f" ]; then continue; fi
  case "$f" in plugins/*) pd="$(dirname "$f")"; pd="${pd%/}"; ;; *) pd=. ;; esac
  if [ ! -f "$O/$f" ]; then            # added by the merge
    [ -d "$D/$(echo "$f" | cut -d/ -f1-2)" ] || [ "$pd" = . ] || { echo "skip (live lacks the plugin): $f"; continue; }
    [ -f "$D/$f" ] && cmp -s "$D/$f" "$W/$f" && continue
    mkdir -p "$D/$(dirname "$f")"; cp "$W/$f" "$D/$f"; changed="$changed $f"; echo "added: $f"; continue
  fi
  if [ ! -f "$W/$f" ]; then            # removed by the merge
    [ -f "$D/$f" ] || continue
    cmp -s "$D/$f" "$O/$f" && { rm -f "$D/$f"; changed="$changed $f"; echo "removed: $f"; continue; }
    echo "CONFLICT (removed by merge, live differs): $f"; conflicts=$((conflicts+1)); continue
  fi
  if [ ! -f "$D/$f" ]; then echo "skip (live lacks the file): $f"; continue; fi
  if cmp -s "$D/$f" "$O/$f"; then cp "$W/$f" "$D/$f"; changed="$changed $f"; echo "replaced: $f"
  elif cmp -s "$D/$f" "$W/$f"; then echo "already new: $f"
  else
    cp "$D/$f" "$TMP/m"; if git merge-file -q "$TMP/m" "$O/$f" "$W/$f"; then cp "$TMP/m" "$D/$f"; changed="$changed $f"; echo "merged: $f"
    elif python3 -I - "$f" "$D/$f" "$O/$f" "$W/$f" <<'PY'
# fallback when live is OLDER than main in the same region (live lags main): apply only the delta old -> new.
#   .json: top-level keys that differ old -> new are set from new (live key must be absent or equal to old).
#   config.yaml: pure insertions old -> new are inserted after the same preceding line in live (first match); any
#   deletion or replacement in the delta is a conflict.
import difflib, json, sys
f, live, old, new = sys.argv[1:5]
if f.endswith(".json"):
    L, O, N = (json.load(open(x, encoding="utf-8")) for x in (live, old, new))
    for k in set(O) | set(N):
        if O.get(k) == N.get(k): continue
        if k in L and L[k] != O.get(k) and L[k] != N.get(k): sys.exit("live key differs from old and new: " + k)
        if k in N: L[k] = N[k]
        else: L.pop(k, None)
    open(live, "w", encoding="utf-8").write(json.dumps(L, ensure_ascii=False, indent=2) + "\n")
elif f == "config.yaml":
    Lt, Ot, Nt = (open(x, encoding="utf-8").read().split("\n") for x in (live, old, new))
    ops = [o for o in difflib.SequenceMatcher(None, Ot, Nt, autojunk=False).get_opcodes() if o[0] != "equal"]
    if any(o[0] != "insert" for o in ops): sys.exit("delta has a deletion or replacement")
    for tag, i1, i2, j1, j2 in reversed(ops):
        anchor = Ot[i1 - 1]
        idx = [n for n, l in enumerate(Lt) if l == anchor]
        if len(idx) != 1: sys.exit("anchor not unique in live: %r (%d)" % (anchor[:40], len(idx)))
        Lt[idx[0] + 1:idx[0] + 1] = Nt[j1:j2]
    open(live, "w", encoding="utf-8").write("\n".join(Lt))
else: sys.exit("no fallback for " + f)
PY
    then changed="$changed $f"; echo "delta-applied: $f"
    else echo "CONFLICT (3-way): $f"; conflicts=$((conflicts+1)); fi
  fi
done <<<"$files"
echo "profiel-$N: changed $(echo $changed | wc -w) files, conflicts $conflicts"
[ "$conflicts" = 0 ] || die "conflicts, stopping"
[ "$MODE" = report ] && exit 0
[ -n "$changed" ] || { echo "nothing to change"; exit 0; }
( cd "$TMP/deliv" && find . -type f | sed 's|^\./||' | LC_ALL=C sort | xargs shasum -a 256 > "$TMP/SHA256SUMS" ) && mv "$TMP/SHA256SUMS" "$TMP/deliv/SHA256SUMS"
ALLOW_BUNDLE_CHANGE="${changed# }" "$ROOT/hack/family-ai/build-bundle.sh" "$N" "$TMP/deliv"
