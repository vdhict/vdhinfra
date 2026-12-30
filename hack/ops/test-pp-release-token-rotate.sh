#!/usr/bin/env bash
# Test of pp-release-token-rotate.sh with fake kubectl, ssh and registry check. No network, no cluster.
# Runs the script with /bin/bash (3.2 on the Mini); BASH_UNDER_TEST overrides.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d) && [ -n "$T" ] && [ -d "$T" ] || { echo "mktemp failed, nothing run" >&2; exit 1; }; trap 'rm -rf "$T"' EXIT
mkdir "$T/bin" "$T/home" || { echo "setup failed, nothing run" >&2; exit 1; }
REAL_PY=$(command -v python3); export REAL_PY T LOG="$T/calls"
TOKEN=faketoken0123456789012345678901234567890
AUTH=$(printf 'pka-release:%s' "$TOKEN" | base64 | tr -d '\n')
CONFIG="{\"auths\": {\"forge.bluejungle.net\": {\"auth\": \"$AUTH\"}}}"

cat > "$T/bin/kubectl" <<'FAKE'
#!/usr/bin/env bash
# psql statements are matched as a whole: a delete that lost its user filter is "unexpected"
uid="uid=(select id from \"user\" where name='pka-release')"
last="${!#}"; name=$(cat "$T/name" 2>/dev/null)
case "$*" in
  *"get pods"*) echo pod/forge-pg-1; exit ;;
  *generate-access-token*)
    while [ $# -gt 0 ]; do [ "$1" != --token-name ] || echo "$2" > "$T/name"; shift; done
    echo mint >> "$LOG"; [ -z "${FAIL_MINT:-}" ] || exit 1; echo faketoken0123456789012345678901234567890; exit ;;
  *"create secret"*) for a; do case "$a" in --from-file=*) cat "${a#--from-file=.dockerconfigjson=}" ;; esac; done; exit ;;
  *"apply -f -"*)
    if [ -n "${FAIL_APPLY:-}" ]; then echo "error when applying patch: $(cat)" >&2; exit 1; fi
    cat > "$T/secret"; echo apply >> "$LOG"; exit ;;
esac
case "$last" in
  "select count(*) from access_token where name='pp-release-"*"' and $uid") echo 0 ;;
  "delete from access_token where $uid and name<>'$name' returning 1")
    echo delete-old >> "$LOG"; [ -z "${FAIL_DELETE_OLD:-}" ] || exit 1; printf '1\nDELETE 1\n' ;;
  "delete from access_token where name='$name' and $uid")
    echo delete-new >> "$LOG"; [ -z "${FAIL_DELETE_NEW:-}" ] || exit 1 ;;
  *) echo "unexpected: $*" >> "$LOG"; exit 1 ;;
esac
FAKE
cat > "$T/bin/ssh" <<'FAKE'
#!/usr/bin/env bash
if [ "${!#}" = true ]; then echo preflight >> "$LOG"; [ -z "${FAIL_PREFLIGHT:-}" ]; exit; fi
cat > "$T/auth"; echo write >> "$LOG"
[ -z "${KILL_AT_WRITE:-}" ] || { kill -TERM "$PPID"; exit 0; }
[ -z "${FAIL_WRITE:-}" ]
FAKE
cat > "$T/bin/python3" <<'FAKE'
#!/usr/bin/env bash
# the registry check is the only call with exactly "- <dir>"
if [ $# = 2 ] && [ "$1" = - ]; then
  cat >/dev/null; [ -z "${KILL_AT_CHECK:-}" ] || kill -TERM "$(ps -o ppid= -p "$PPID" | tr -d ' ')"
  echo "${REG_CODE:-200}"; exit
fi
exec "$REAL_PY" "$@"
FAKE
chmod +x "$T/bin/"*

fails=0
# t <name> <ok|fail> <expected calls> <expected text> [VAR=value ...]
t() {
  local name=$1 want=$2 calls=$3 text=$4 out rc got why=; shift 4
  : > "$LOG"; rm -f "$T/name" "$T/auth" "$T/secret"
  rm -rf "$T/home/.local"; case " $* " in *" HOLD_LOCK=1 "*) mkdir -p "$T/home/.local/state/pp-release-token-rotate.lock" ;; esac
  # own PATH (fakes, then system tools only) and empty KUBECONFIG: a call the fakes miss cannot reach a real cluster,
  # it fails with "command not found" and the script stops closed
  out=$(env -i HOME="$T/home" PATH="$T/bin:/usr/bin:/bin" KUBECONFIG= PP_ROTATE_LOCK="$T/otherlock" REAL_PY="$REAL_PY" T="$T" LOG="$LOG" "$@" "${BASH_UNDER_TEST:-/bin/bash}" "$here/pp-release-token-rotate.sh" 2>&1); rc=$?
  got=$(tr '\n' ' ' < "$LOG"); got=${got% }
  { [ "$want" = ok ] && [ $rc != 0 ]; } && why="exit $rc"
  { [ "$want" = fail ] && [ $rc = 0 ]; } && why="exit 0"
  [ "$got" = "$calls" ] || why="calls [$got] want [$calls]"
  [[ $out == *"$text"* ]] || why="message misses: $text"
  [[ $out == *"$TOKEN"* || $out == *"$AUTH"* ]] && why="token in output"
  [ ! -f "$T/auth" ] || [ "$(cat "$T/auth")" = "$CONFIG" ] || why="wrong auth.json input"
  [ ! -f "$T/secret" ] || [ "$(cat "$T/secret")" = "$CONFIG" ] || why="wrong Secret input"
  if [ -n "$why" ]; then
    echo "FAIL $name: $why"; out=${out//$TOKEN/<token>}; printf '%s\n' "${out//$AUTH/<auth>}"; fails=$((fails+1))
  else echo "ok   $name"; fi
}

t "happy path"                ok   "preflight mint write apply delete-old"  "deleted 1 older token(s)"
t "second rotation refused"   fail ""                                       "another rotation is running" HOLD_LOCK=1
t "lock path cannot be overridden" fail ""                                  "another rotation is running" HOLD_LOCK=1 PP_ROTATE_LOCK=/nonexistent/x
t "build machine unreachable" fail "preflight"                              "nothing changed"            FAIL_PREFLIGHT=1
t "mint fails"                fail "preflight mint delete-new"              "deleted again"              FAIL_MINT=1
t "registry rejects"          fail "preflight mint delete-new"              "HTTP 401"                   REG_CODE=401
t "new token not removable"   fail "preflight mint delete-new"              "delete the unused token"    REG_CODE=401 FAIL_DELETE_NEW=1
t "killed before the write"   fail "preflight mint delete-new"              "deleted again"              KILL_AT_CHECK=1
t "write fails or unknown"    fail "preflight mint write"                   "both tokens kept"           FAIL_WRITE=1
t "killed during the write"   fail "preflight mint write"                   ""                           KILL_AT_WRITE=1
t "Secret apply fails"        fail "preflight mint write"                   "older tokens kept"          FAIL_APPLY=1
t "old tokens not deleted"    fail "preflight mint write apply delete-old"  "STILL VALID"                FAIL_DELETE_OLD=1
[ ! -d "$T/home/.local/state/pp-release-token-rotate.lock" ] || { echo "FAIL lock left behind"; fails=$((fails+1)); }
[ $fails = 0 ] && echo "all passed" || { echo "$fails failed"; exit 1; }
