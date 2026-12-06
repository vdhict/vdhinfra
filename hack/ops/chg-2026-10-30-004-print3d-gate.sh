#!/usr/bin/env bash
# chg-2026-10-30-004 (tsk-2026-10-30-010): smoke + trivy gate for a local print3d image before publish (Argus 16-11 B2/B3).
# Writes two write-once evidence files that name the image id; chg-2026-10-30-004-print3d-publish.sh index refuses
# unless both carry "image id <id>" and their PASS line.
#
# Usage: chg-2026-10-30-004-print3d-gate.sh smoke <image> <evidence-file>
#        chg-2026-10-30-004-print3d-gate.sh scan  <image> <evidence-file> <work-dir>
#
# smoke: uid 10001, network none, read-only rootfs, tmpfs /tmp only, PRINT3D_PYTHON=/usr/bin/python3 (as in the
#        cluster-wires deploy): print3d --help, check-config on config.example.toml, slicer-headless --help,
#        squashfs-root readable, no .git, no slicer.AppImage left.
# scan:  trivy 0.76.1 (mise pin), vuln + secret scanners, DB date recorded. Blocks on
#          - any secret finding except the known dummy fixture tests/test_print3d.py (d22d8b6);
#          - any HIGH/CRITICAL OS package finding with a fixed version;
#          - any HIGH/CRITICAL non-OS finding outside /opt/slicer; any unfixed OS CRITICAL (ask first).
#        Recorded as accepted risk, not blocking: findings inside /opt/slicer (vendor Orca bundle) and OS HIGH without a
#        fix. A CRITICAL inside /opt/slicer that is not in the 30-10 baseline (swiper) stops the gate: ask first.
# Nothing secret is printed: secret findings are reported by rule id and path only.
set -euo pipefail
umask 077
P=$HOME/.local/opt/podman-6.1.3/bin/podman
T=$HOME/.local/share/mise/installs/trivy/0.76.1/trivy
mode=${1:?smoke|scan}; IMG=${2:?image}; EV=${3:?evidence file}
[ ! -e "$EV" ] || { echo "STOP evidence $EV exists (write-once)"; exit 2; }
ID=$("$P" image inspect "$IMG" --format '{{.Id}}')
REV=$("$P" image inspect "$IMG" --format '{{index .Labels "org.opencontainers.image.revision"}}')
ARCH=$("$P" image inspect "$IMG" --format '{{.Architecture}}')

smoke() {
  run() { "$P" run --rm --platform linux/amd64 --network none --read-only --tmpfs /tmp --user 10001 \
            -e PRINT3D_PYTHON=/usr/bin/python3 "$@"; }
  fail=0
  {
    echo "# print3d smoke $(date -u +%FT%TZ)"
    echo "image id $ID"
    echo "revision $REV arch $ARCH"
    out=$(run "$IMG" --help 2>&1 | head -1); echo "print3d --help: $out"
    case "$out" in usage:*) ;; *) fail=1;; esac
    out=$(run --entrypoint /bin/sh "$IMG" -c 'cd /opt/print3d && bin/print3d --config config.example.toml check-config' 2>&1 | tail -1)
    echo "check-config (config.example.toml): $out"; [ "$out" = "config: valid" ] || fail=1
    out=$(run --entrypoint /bin/sh "$IMG" -c 'cd /opt/print3d && timeout 180 bin/slicer-headless --help >/tmp/h 2>&1; rc=$?; grep -m1 -o "Snapmaker_Orca-[0-9.]*" /tmp/h; echo rc=$rc')
    echo "slicer-headless --help: $(echo $out)"; case "$out" in *Snapmaker_Orca-*rc=0*) ;; *) fail=1;; esac
    out=$(run --entrypoint /bin/sh "$IMG" -c 'id -u; test -r /opt/slicer/squashfs-root/AppRun && test -x /opt/slicer/squashfs-root/AppRun && echo apprun-rx; ls /opt/slicer/squashfs-root/resources/profiles/Snapmaker >/dev/null && echo profiles-readable; test -e /opt/print3d/.git && echo GIT-PRESENT || echo git-absent; test -e /opt/slicer/slicer.AppImage && echo APPIMAGE-PRESENT || echo appimage-absent')
    echo "checks: $(echo $out)"
    [ "$(echo $out)" = "10001 apprun-rx profiles-readable git-absent appimage-absent" ] || fail=1
    [ "$ARCH" = amd64 ] || fail=1
    [ $fail = 0 ] && echo "SMOKE PASS" || echo "SMOKE FAIL"
  } > "$EV" 2>&1
  cat "$EV"; [ $fail = 0 ]
}

scan() {
  W=${4:?work dir}; mkdir -p "$W"
  TAR="$W/image-${ID:0:12}.docker.tar"; J="$W/trivy-${ID:0:12}.json"
  [ -e "$TAR" ] || "$P" save --format docker-archive -o "$TAR" "$IMG"
  "$T" image --input "$TAR" --scanners vuln,secret --format json -o "$J" >"$W/trivy-${ID:0:12}.log" 2>&1 || {
    tail -5 "$W/trivy-${ID:0:12}.log"; echo "STOP trivy failed"; exit 3; }
  python3 -I - "$J" "$ID" "$REV" "$("$T" --version | sed -n 's/^ *UpdatedAt: //p' | head -1)" > "$EV" <<'EOF'
import json, sys, collections
j, iid, rev, dbdate = sys.argv[1:5]
d = json.load(open(j))
print("# print3d trivy gate (trivy 0.76.1, vuln+secret)")
print("image id %s" % iid)
print("revision %s, vuln DB updated %s" % (rev, dbdate or "unknown"))
OSCLASS = "os-pkgs"
BASELINE_ORCA_CRIT = {"swiper"}
block, accepted, sec_ok = [], collections.Counter(), 0
counts = collections.Counter()
for r in d.get("Results", []):
    tgt, cls = r.get("Target", ""), r.get("Class", "")
    for s in r.get("Secrets") or []:
        if tgt.endswith("opt/print3d/tests/test_print3d.py") or tgt.endswith("tests/test_print3d.py"):
            sec_ok += 1
        else:
            block.append("secret %s in %s" % (s.get("RuleID"), tgt))
    for v in r.get("Vulnerabilities") or []:
        sev = v.get("Severity"); counts[sev] += 1
        if sev not in ("HIGH", "CRITICAL"):
            continue
        path = v.get("PkgPath") or tgt
        in_slicer = "opt/slicer" in path
        fixed = bool(v.get("FixedVersion"))
        name = "%s %s %s (%s)" % (sev, v.get("VulnerabilityID"), v.get("PkgName"), path)
        if cls == OSCLASS and fixed:
            block.append("fixable OS " + name)
        elif cls == OSCLASS and sev == "CRITICAL":
            block.append("unfixed OS CRITICAL (ask first) " + name)
        elif not in_slicer and cls != OSCLASS:
            block.append("outside /opt/slicer " + name)
        elif in_slicer and sev == "CRITICAL" and v.get("PkgName") not in BASELINE_ORCA_CRIT:
            block.append("NEW CRITICAL in Orca bundle (ask first) " + name)
        else:
            accepted["%s %s %s" % (sev, "slicer" if in_slicer else "os", "fix" if fixed else "nofix")] += 1
            print("accepted: " + name + (" fixed in " + v["FixedVersion"] if fixed else " no fix"))
print("totals by severity: %s" % dict(counts))
print("secret findings allowed (known dummy fixture tests/test_print3d.py): %d" % sec_ok)
print("accepted risk groups: %s" % dict(accepted))
for b in block:
    print("BLOCK " + b)
print("SCAN GATE PASS" if not block else "SCAN GATE FAIL (%d)" % len(block))
EOF
  cat "$EV"; grep -qx "SCAN GATE PASS" "$EV"
}

case "$mode" in smoke) smoke ;; scan) scan "$@" ;; *) echo "usage: $0 smoke|scan ..."; exit 64;; esac
