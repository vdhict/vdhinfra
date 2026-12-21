#!/usr/bin/env bash
# Offline proof for the SOPS keyring (PQC B3 to B8): throwaway keys in a temp dir, a dummy file.
# Prints PASS/FAIL lines only, never a key or a value. Touches no cluster, no repo file, no real key.
set -u
T=$(mktemp -d) || exit 2
trap 'rm -rf "$T"' EXIT
chmod 700 "$T"
fail=0
check() { # name, expected (0 = succeeds, 1 = must fail), command...
  local name=$1 want=$2 got
  shift 2
  if "$@" >/dev/null 2>&1; then got=0; else got=1; fi
  if [ "$got" = "$want" ]; then echo "PASS $name"; else echo "FAIL $name"; fail=$((fail + 1)); fi
}
dec() { SOPS_AGE_KEY_FILE=$1 sops -d "$2"; }

age-keygen -o "$T/x.key" >/dev/null 2>&1
age-keygen -pq -o "$T/pq.key" >/dev/null 2>&1
XR=$(age-keygen -y "$T/x.key")
PR=$(age-keygen -y "$T/pq.key")
cat "$T/x.key" "$T/pq.key" > "$T/both.key"
chmod 600 "$T"/*.key
# own config in the temp dir so a .sops.yaml in the caller's repo never applies
printf 'creation_rules:\n  - path_regex: ".*"\n' > "$T/.sops.yaml"
cd "$T" || exit 2
printf 'canary: dummy-%s\n' "$$" > "$T/plain.yaml"

# dual phase (B6): both recipients
sops -e --age "$XR,$PR" plain.yaml > dual.sops.yaml
check "dual: X25519 identity decrypts" 0 dec "$T/x.key" "$T/dual.sops.yaml"
check "dual: PQ identity decrypts" 0 dec "$T/pq.key" "$T/dual.sops.yaml"
check "dual: two-line keyring (cluster secret shape) decrypts" 0 dec "$T/both.key" "$T/dual.sops.yaml"

# PQ-only (B7): sops rotate --rm-age gives a new data key and drops X25519
cp "$T/dual.sops.yaml" "$T/pq.sops.yaml"
SOPS_AGE_KEY_FILE=$T/both.key sops rotate -i --rm-age "$XR" "$T/pq.sops.yaml" >/dev/null 2>&1
check "pq-only after rotate: PQ identity decrypts" 0 dec "$T/pq.key" "$T/pq.sops.yaml"
check "pq-only after rotate: X25519 identity fails" 1 dec "$T/x.key" "$T/pq.sops.yaml"
check "pq-only after rotate: two-line keyring still decrypts" 0 dec "$T/both.key" "$T/pq.sops.yaml"
n=$(grep -c 'recipient: age1' "$T/pq.sops.yaml")
c=$(grep 'recipient: age1' "$T/pq.sops.yaml" | grep -vc 'age1pq1')
if [ "$n" = 1 ] && [ "$c" = 0 ]; then echo "PASS pq-only file carries 1 recipient, 0 classic"; else echo "FAIL recipient count n=$n classic=$c"; fail=$((fail + 1)); fi

# value round trip, compared by hash prefix only
a=$(dec "$T/pq.key" "$T/pq.sops.yaml" | shasum -a 256 | cut -c1-8)
b=$(shasum -a 256 < "$T/plain.yaml" | cut -c1-8)
if [ "$a" = "$b" ]; then echo "PASS value round trip (hash prefix equal)"; else echo "FAIL value round trip"; fail=$((fail + 1)); fi

# B8 shape: keyring with only the PQ identity (X25519 line retired)
check "B8: PQ-only keyring decrypts the PQ-only file" 0 dec "$T/pq.key" "$T/pq.sops.yaml"
echo "failures=$fail"
exit "$fail"
