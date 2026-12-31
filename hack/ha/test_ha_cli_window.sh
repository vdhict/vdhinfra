#!/usr/bin/env bash
set -euo pipefail

cli="$(dirname "$0")/ha-cli.sh"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export PATH="$tmp:$PATH" HA_URL="http://ha.invalid/api" HA_TOKEN_FILE="$tmp/token"
printf 'dummy\n' > "$HA_TOKEN_FILE"
cat > "$tmp/curl" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "${!#}" > "$0.url"
printf '[]\n'
EOF
chmod +x "$tmp/curl"

stamp='[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z'
check_window() {
  local cmd=$1 path=$2 before after url start end
  local pattern="/$path/($stamp)[?](.*&)?end_time=($stamp)(&|$)"
  before=$(date -u +%s)
  "$cli" "$cmd" sensor.test 72 >/dev/null
  after=$(date -u +%s)
  url=$(cat "$tmp/curl.url")
  if [[ $url =~ $pattern ]]; then
    start=$(date -ju -f '%Y-%m-%dT%H:%M:%SZ' "${BASH_REMATCH[1]}" +%s)
    end=$(date -ju -f '%Y-%m-%dT%H:%M:%SZ' "${BASH_REMATCH[3]}" +%s)
    if (( before <= start + 72*3600 && start + 72*3600 <= after &&
          before <= end && end <= after )); then
      return 0
    fi
  fi
  echo "Unexpected 72-hour window for $cmd: $url" >&2
  exit 1
}

check_window history history/period
check_window logbook logbook
