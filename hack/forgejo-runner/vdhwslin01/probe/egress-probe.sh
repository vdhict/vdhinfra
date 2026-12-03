#!/usr/bin/env bash
# wq-204 / Argus G5 egress probe (chg-2026-11-06-005). Runs INSIDE a job
# container on the vdhwslin01 runner (a workflow step: `bash egress-probe.sh`),
# so it measures the real path: job container -> VM dockerd bridge -> slirp ->
# host nft (uid runner). No token, no POST, no secret: status codes and curl
# exit codes only.
#
# Round A before, round B after a docker buildx build (the compliance job's
# fetches fail only after its image builds: runs 280-282, 476, 488, 489).
# It also checks the wq-204 pre-load as the job sees it.
# Exit 0 = every expected line held; non-zero = the first failing class.
set -uo pipefail
PRELOAD_PIN=ca69b3d3cd08f889a49dc0a383122f71cc528b83803671df5fd874d97485b108
RULES_FILE=/opt/vdh-preload/semgrep-rules-a84ff9cc2453ca91d581380de4b8b3f272f6f4be.tar.gz
SYFT_FILE=/opt/vdh-preload/syft_1.54.0_linux_amd64.tar.gz
SYFT_PIN=54a87372498168b2d033e876fd41fa4e8035b872699e525a57046e1f2f09c860
RULES_PIN=b227c2d234ffd9c84c4dbd6619a5897a7192637c141baeace3bfc37b0715a887
# name|url|expect: "ok" = HTTP 2xx/3xx, "blocked" = must NOT connect (LAN by design)
TARGETS=(
  "github-release|https://github.com/google/osv-scanner/releases/download/v2.6.0/osv-scanner_linux_amd64|ok"
  "grype-listing|https://grype.anchore.io/databases/v6/latest.json|ok"
  "deb-debian|https://deb.debian.org/debian/dists/trixie/Release|ok"
  "code-forgejo|https://code.forgejo.org/api/healthz|ok"
  "osv-api|https://api.osv.dev/v1/vulns/OSV-2020-111|ok"
  "ntfy-lan|https://ntfy.bluejungle.net/v1/health|blocked"
)
rc=0
round() {
  local tag="$1" t name url exp code cerr ip
  for t in "${TARGETS[@]}"; do
    IFS='|' read -r name url exp <<<"$t"
    ip="$(getent ahostsv4 "$(cut -d/ -f3 <<<"$url")" 2>/dev/null | awk 'NR==1{print $1}')"
    code="$(curl -s -o /dev/null -r 0-0 -m 20 --connect-timeout 10 -w '%{http_code}' "$url")"; cerr=$?
    printf '%s %-15s a=%-15s http=%s curl_exit=%s expect=%s\n' "$tag" "$name" "${ip:-NXDOMAIN}" "$code" "$cerr" "$exp"
    if [[ "$exp" == ok && ! "$code" =~ ^[23] ]]; then rc=1; fi
    if [[ "$exp" == blocked && "$code" =~ ^[2345] ]]; then rc=1; fi
  done
}
echo "probe start $(date -u +%Y%m%dT%H%M%SZ) host=$(hostname) resolv=$(awk '/^nameserver/{printf "%s ", $2}' /etc/resolv.conf)"
round A
d="$(mktemp -d)"
printf 'FROM docker.io/library/debian:trixie-slim\nRUN apt-get update -qq && apt-get install -y -qq --no-install-recommends ca-certificates curl >/dev/null && curl -fsS -o /dev/null https://deb.debian.org/debian/dists/trixie/Release\n' > "$d/Containerfile"
if docker buildx build --load -t wq204-probe:local -f "$d/Containerfile" "$d" >/dev/null 2>"$d/build.err"; then echo "buildx build ok"
else echo "buildx build FAILED: $(tail -c 400 "$d/build.err" | tr '\n' ' ')"; rc=2; fi
docker image rm --force wq204-probe:local >/dev/null 2>&1 || true
round B
if [[ "${PP_COMPLIANCE_PRELOAD:-}" == /opt/vdh-preload ]] && [[ -r /opt/vdh-preload/osv-scanner_linux_amd64 ]] \
   && [[ "$(sha256sum /opt/vdh-preload/osv-scanner_linux_amd64 | cut -d' ' -f1)" == "$PRELOAD_PIN" ]] \
   && [[ -f "$RULES_FILE" && ! -L "$RULES_FILE" && "$(sha256sum "$RULES_FILE" | cut -d' ' -f1)" == "$RULES_PIN" ]] \
   && [[ -f "$SYFT_FILE" && ! -L "$SYFT_FILE" && "$(sha256sum "$SYFT_FILE" | cut -d' ' -f1)" == "$SYFT_PIN" ]] \
   && ! touch /opt/vdh-preload/.w 2>/dev/null; then
  echo "preload ok: PP_COMPLIANCE_PRELOAD set, osv-scanner, semgrep-rules and syft pinned, mount read-only"
else echo "preload NOT ok (env='${PP_COMPLIANCE_PRELOAD:-}')"; rc=3; fi
echo "probe end $(date -u +%Y%m%dT%H%M%SZ) rc=$rc"
exit "$rc"
