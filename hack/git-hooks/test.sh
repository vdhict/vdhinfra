#!/bin/bash
# Tests for pre-push, in a temporary repo with synthetic files. Never prints a real term.
# Usage: hack/git-hooks/test.sh
set -u
here=$(cd "$(dirname "$0")" && pwd)
HOOK="$here/pre-push"
FILTER_DIR="${PREPUSH_FILTER_DIR_REAL:-$HOME/Code/pka-wires/chase/bin}"
FAMILY_REAL="$HOME/.config/family-ai-eval/prompt-termen.txt"
[ -f "$FAMILY_REAL" ] && [ -f "$FILTER_DIR/client_filter.py" ] || { echo "STOP: real lists or client_filter missing"; exit 1; }
T=$(mktemp -d "${TMPDIR:-/tmp}/prepush-test.XXXXXX")
trap 'mv "$T" "$T.done" 2>/dev/null' EXIT   # no rm: leave to the OS tmp cleanup
pass=0; fail=0

# synthetic client term list (own key; the term is a made-up word)
mkdir -p "$T/terms"
python3 -I - "$FILTER_DIR" "$T/terms" <<'PY' || { echo "STOP: cannot build synthetic term list"; exit 1; }
import sys, os
sys.path.insert(0, sys.argv[1])
from client_filter import new_key, digest, term_digests, render
d = sys.argv[2]; k = new_key(); key = bytes.fromhex(k)
ds = term_digests(["zqxsyntheticco"], key, org=True) | {digest(["zqxsentinel"], key)}
open(d + "/hmac-key", "w").write(k + "\n")
open(d + "/sentinel", "w").write(digest(["zqxsentinel"], key) + "\n")
open(d + "/client-terms.sha256", "w").write(render(ds))
PY

# family term read at runtime (first one that is not an owner token), never printed
FAM=$(python3 -I - "$FAMILY_REAL" "$here/owner-allow.txt" <<'PY'
import sys, re
own = {l.strip().lower() for l in open(sys.argv[2]) if l.strip() and not l.startswith("#")}
for l in open(sys.argv[1]):
    t = l.strip()
    if t and not t.startswith("#") and re.fullmatch(r"[A-Za-z]+", t) and t.lower() not in own:
        print(t); break
PY
)
OWN=$(grep -v '^#' "$here/owner-allow.txt" | head -1)
[ -n "$FAM" ] && [ -n "$OWN" ] || { echo "STOP: no family term / owner token"; exit 1; }

mkrepo() { # $1 name -> repo with origin/main = initial commit
  local r="$T/$1"; mkdir -p "$r/hack/git-hooks"
  git init -q -b main "$r"; cp "$here/owner-allow.txt" "$here/term-allow.txt" "$r/hack/git-hooks/"
  git -C "$r" config user.name t; git -C "$r" config user.email t@t
  echo base > "$r/base.txt"; git -C "$r" add -A; git -C "$r" commit -qm base
  git -C "$r" update-ref refs/remotes/origin/main HEAD
  echo "$r"
}
run() { # $1 repo, $2 remote sha, $3 local sha; extra env via E
  (cd "$1" && printf 'refs/heads/x %s refs/heads/x %s\n' "$3" "$2" | env PREPUSH_TEST=1 \
    PREPUSH_CLIENT_TERMS="${CT:-$T/terms/client-terms.sha256}" PREPUSH_FAMILY_LIST="${FL:-$FAMILY_REAL}" \
    PREPUSH_FILTER_DIR="${FD:-$FILTER_DIR}" "$HOOK") 2>"$T/err" >"$T/out"
}
check() { # name expected_rc actual_rc [must-match-in-out]
  local ok=1; [ "$2" = "$3" ] || ok=0
  if [ -n "${4:-}" ] && ! grep -q -- "$4" "$T/out"; then ok=0; fi
  # the output must never carry a term
  if grep -qi -- "zqxsyntheticco\|$FAM" "$T/out" "$T/err"; then ok=0; echo "  LEAK in output"; fi
  if [ $ok = 1 ]; then pass=$((pass+1)); echo "PASS $1"; else fail=$((fail+1)); echo "FAIL $1 (rc=$3, want $2)"; fi
}
commit() { # repo file content -> prints new sha
  mkdir -p "$(dirname "$1/$2")"; printf '%s\n' "$3" >> "$1/$2"
  git -C "$1" add -A; git -C "$1" commit -qm c; git -C "$1" rev-parse HEAD
}

R=$(mkrepo clean); B=$(git -C "$R" rev-parse HEAD)
S=$(commit "$R" notes.md "plain harmless text about nodes"); run "$R" "$B" "$S"; check "clean push passes" 0 $?

R=$(mkrepo client); B=$(git -C "$R" rev-parse HEAD)
S=$(commit "$R" notes.md "ok"; ); S=$(commit "$R" notes.md "meeting with ZqxSyntheticCo tomorrow"); run "$R" "$B" "$S"
rc=$?; check "client-term line refused" 1 $rc "REFUSED: notes.md:2 (client)"

R=$(mkrepo fam); B=$(git -C "$R" rev-parse HEAD)
S=$(commit "$R" notes.md "thanks to $FAM for the idea"); run "$R" "$B" "$S"; rc=$?; check "family-term line refused" 1 $rc "REFUSED: notes.md:1 (family)"

R=$(mkrepo own); B=$(git -C "$R" rev-parse HEAD)
S=$(commit "$R" notes.md "signed $OWN"); run "$R" "$B" "$S"; check "owner name passes" 0 $?

R=$(mkrepo sops); B=$(git -C "$R" rev-parse HEAD)
S=$(commit "$R" secret.sops.yaml "data: ZqxSyntheticCo"); run "$R" "$B" "$S"; check "SOPS file exempt from client scan" 0 $?

R=$(mkrepo allow); B=$(git -C "$R" rev-parse HEAD)
LINE="the allowlisted line says ZqxSyntheticCo here"
printf '%s\n' "$(printf %s "$LINE" | shasum -a 256 | cut -d' ' -f1)" >> "$R/hack/git-hooks/term-allow.txt"
S=$(commit "$R" notes.md "$LINE"); run "$R" "$B" "$S"; check "allowlisted fingerprint passes" 0 $?
S2=$(commit "$R" notes.md "$LINE x"); run "$R" "$S" "$S2"; rc=$?; check "near-miss line (other fingerprint) refused" 1 $rc "(client)"

R=$(mkrepo missing); B=$(git -C "$R" rev-parse HEAD); S=$(commit "$R" notes.md "plain")
CT="$T/nope" run "$R" "$B" "$S"; check "missing client list fails closed" 1 $?
FL="$T/nope" run "$R" "$B" "$S"; check "missing family list fails closed" 1 $?
FD="$T/nope" run "$R" "$B" "$S"; check "missing client_filter fails closed" 1 $?

# marked list lines ("achternaam: X", "school: X") still count by their value (Argus F2, 13-12); synthetic terms only
printf 'achternaam: Zqxsyntheticsur\nSchool:  Zqxsyntheticsch\n' > "$T/fam-marked.txt"
R=$(mkrepo marked); B=$(git -C "$R" rev-parse HEAD)
S=$(commit "$R" notes.md "met Zqxsyntheticsur gesproken"); FL="$T/fam-marked.txt" run "$R" "$B" "$S"; check "marked surname line refused" 1 $? "REFUSED: notes.md:1 (family)"
R=$(mkrepo marked2); B=$(git -C "$R" rev-parse HEAD)
S=$(commit "$R" notes.md "bij Zqxsyntheticsch op bezoek"); FL="$T/fam-marked.txt" run "$R" "$B" "$S"; check "marked school line refused" 1 $? "REFUSED: notes.md:1 (family)"

R=$(mkrepo newbr); S=$(commit "$R" notes.md "fine"); S=$(commit "$R" notes.md "a ZqxSyntheticCo line")
run "$R" 0000000000000000000000000000000000000000 "$S"; rc=$?; check "new-branch push refused on client" 1 $rc "(client)"
R=$(mkrepo newbrok); S=$(commit "$R" notes.md "fine"); run "$R" 0000000000000000000000000000000000000000 "$S"; check "new-branch clean push passes" 0 $?

R=$(mkrepo hist); B=$(git -C "$R" rev-parse HEAD)
S=$(commit "$R" notes.md "ZqxSyntheticCo"); git -C "$R" revert --no-edit HEAD >/dev/null; S2=$(git -C "$R" rev-parse HEAD)
run "$R" "$B" "$S2"; check "term added then removed in history refused" 1 $?

# G6 preventive (wq-140): the hook runs the cluster-wires pin guard on the pushed tree (real interpreter selection:
# no PIN_GUARD_PYTHON override, so python3 or uv with PyYAML is found as on a real push).
pinrepo() { # $1 name -> repo whose origin/main holds a pinned wires source + the real guard
  local r; r=$(mkrepo "$1"); local s="$r/kubernetes/main/apps/mypka/wires/source"
  mkdir -p "$s" "$r/hack/ops/pin-guard"; cp "$here/../ops/pin-guard/cluster-wires-pin-guard.py" "$r/hack/ops/pin-guard/"
  printf -- '---\napiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nresources:\n  - ./gitrepository.yaml\n' > "$s/kustomization.yaml"
  printf -- '---\napiVersion: source.toolkit.fluxcd.io/v1\nkind: GitRepository\nmetadata:\n  name: cluster-wires\nspec:\n  interval: 30m\n  url: ssh://git@forgejo-ssh.devtools.svc.cluster.local:22/VDHICT/cluster-wires.git\n  ref:\n    branch: main\n    commit: 73c860ad758651c29efd63eb69a8dbbdb9654667\n' > "$s/gitrepository.yaml"
  git -C "$r" add -A; git -C "$r" commit -qm wires; git -C "$r" update-ref refs/remotes/origin/main HEAD
  echo "$r"
}
R=$(pinrepo pinok); B=$(git -C "$R" rev-parse HEAD)
sed -i.bak 's/30m/10m/' "$R/kubernetes/main/apps/mypka/wires/source/gitrepository.yaml"; mv "$R/kubernetes/main/apps/mypka/wires/source/gitrepository.yaml.bak" "$T/"
S=$(git -C "$R" add -A && git -C "$R" commit -qm interval && git -C "$R" rev-parse HEAD); run "$R" "$B" "$S"
check "pinned wires change passes the pin guard" 0 $? "PIN-GUARD GREEN"
R=$(pinrepo pinred); B=$(git -C "$R" rev-parse HEAD)
sed -i.bak '/commit: /d' "$R/kubernetes/main/apps/mypka/wires/source/gitrepository.yaml"; mv "$R/kubernetes/main/apps/mypka/wires/source/gitrepository.yaml.bak" "$T/gr2.bak"
S=$(git -C "$R" add -A && git -C "$R" commit -qm unpin && git -C "$R" rev-parse HEAD); run "$R" "$B" "$S"
check "unpinned wires source refused by the pin guard" 1 $? "PIN-GUARD RED"

# SOPS key-name allow (tsk-2026-12-20-142): the allow survives a rotate, a new key with the family term does not.
# Synthetic sops file; the key names carry the family term read at runtime, never printed.
enc() { printf 'ENC[AES256_GCM,data:%s,iv:%s,tag:%s,type:str]' "$1" "QUJDREVGR0g=" "SElKS0xNTk8="; }
keyfp() { printf %s "sops-key:$1" | shasum -a 256 | cut -d' ' -f1; }
R=$(mkrepo sopsrot); B0=$(git -C "$R" rev-parse HEAD)
printf '%s\n' "$(keyfp "doc-$FAM-1.md")" "$(keyfp "doc-$FAM-2.md")" >> "$R/hack/git-hooks/sops-key-allow.txt"
git -C "$R" add -A; git -C "$R" commit -qm allow; git -C "$R" update-ref refs/remotes/origin/main HEAD; B=$(git -C "$R" rev-parse HEAD)
printf 'data:\n    doc-%s-1.md: %s\n    doc-%s-2.md: %s\n' "$FAM" "$(enc AAAA)" "$FAM" "$(enc BBBB)" > "$R/s.sops.yaml"
git -C "$R" add -A; git -C "$R" commit -qm s1; S1=$(git -C "$R" rev-parse HEAD); run "$R" "$B" "$S1"; check "sops: allowed key names pass" 0 $?
printf 'data:\n    doc-%s-1.md: %s\n    doc-%s-2.md: %s\n' "$FAM" "$(enc CCCC)" "$FAM" "$(enc DDDD)" > "$R/s.sops.yaml"
git -C "$R" add -A; git -C "$R" commit -qm rot; S2=$(git -C "$R" rev-parse HEAD); run "$R" "$S1" "$S2"; check "sops: rotate (same keys, new values) passes" 0 $?
printf '    doc-%s-3.md: %s\n' "$FAM" "$(enc EEEE)" >> "$R/s.sops.yaml"
git -C "$R" add -A; git -C "$R" commit -qm newkey; S3=$(git -C "$R" rev-parse HEAD); run "$R" "$S2" "$S3"; rc=$?
check "sops: new key with the family term refused" 1 $rc "REFUSED: s.sops.yaml:4 (family)"
R2=$(mkrepo sopsnoallow); B=$(git -C "$R2" rev-parse HEAD)
printf 'data:\n    doc-%s-1.md: %s\n' "$FAM" "$(enc AAAA)" > "$R2/s.sops.yaml"
git -C "$R2" add -A; git -C "$R2" commit -qm s; S=$(git -C "$R2" rev-parse HEAD); run "$R2" "$B" "$S"; rc=$?
check "sops: unlisted key name refused" 1 $rc "(family)"
R3=$(mkrepo sopsplain); B=$(git -C "$R3" rev-parse HEAD)
printf 'data:\n    plain: %s\n' "$FAM" > "$R3/s.sops.yaml"
git -C "$R3" add -A; git -C "$R3" commit -qm s; S=$(git -C "$R3" rev-parse HEAD); run "$R3" "$B" "$S"; rc=$?
check "sops: plain value with the family term refused" 1 $rc "(family)"
R4=$(mkrepo sopsfake); B=$(git -C "$R4" rev-parse HEAD)
printf 'data:\n    k: ENC[AES256_GCM,data:AAAA,type:str] %s\n' "$FAM" > "$R4/s.sops.yaml"
git -C "$R4" add -A; git -C "$R4" commit -qm s; S=$(git -C "$R4" rev-parse HEAD); run "$R4" "$B" "$S"; rc=$?
check "sops: ENC line with trailing text refused" 1 $rc "(family)"

echo "RESULT: pass=$pass fail=$fail"
[ $fail = 0 ]
