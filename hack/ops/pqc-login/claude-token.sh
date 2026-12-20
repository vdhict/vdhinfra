#!/bin/bash
# claude-token.sh (tsk-2026-12-12-102, tsk-2026-12-20-113): the one-year Claude token for the unattended jobs on the Mini.
#   capture   SANDER runs it (ssh -t): runs `claude setup-token`, keeps the token in a mode-600 file, shows no value.
#   store     SANDER, fallback when capture finds no token: paste it hidden (read -rs); same file.
#   verify    team: proves the token alone makes a headless run work (clean HOME), prints ok/FAIL and the reply length.
#   adopt     team: verify, install pka-claude-headless, point pka-larry-morning and pka-larry-dagploeg at it,
#             syntax-check both, verify again through the wrapper. --dry-run shows what it would change.
#   rollback  team: restore the two scripts from their .pre-pqc copies and remove the token file.
# macOS keychain: not used. Measured 2026-12-20: `security add-generic-password` from an ssh session fails with
# "User interaction is not allowed" (login keychain locked in ssh). The Mini keeps such secrets in mode-600 files.
set -u
umask 077
BIN_DIR="${BIN_DIR:-$HOME/pka-larry-session/bin}"
TOKEN_FILE="${PKA_CLAUDE_TOKEN_FILE:-$HOME/.config/pka-claude/oauth-token}"
REAL="${PKA_CLAUDE_REAL:-$HOME/.local/bin/claude}"
HERE="$(cd "$(dirname "$0")" && pwd)"
TARGETS="pka-larry-morning pka-larry-dagploeg"
CMD="${1:-}"; shift || true
DRY=0; [ "${1:-}" = "--dry-run" ] && DRY=1

tokdir() { mkdir -p "$(dirname "$TOKEN_FILE")"; chmod 700 "$(dirname "$TOKEN_FILE")"; }
shape() {  # prints only the shape of the token file
  [ -s "$TOKEN_FILE" ] || { echo "token file: missing"; return 1; }
  if [ "$(uname)" = Darwin ]; then m=$(stat -f %Lp "$TOKEN_FILE"); else m=$(stat -c %a "$TOKEN_FILE"); fi
  n=$(tr -d '\n' < "$TOKEN_FILE" | wc -c | tr -d ' ')
  p=$(head -c 13 "$TOKEN_FILE")
  echo "token file: mode $m, $n chars, prefix-ok=$([ "$p" = "sk-ant-oat01-" ] && echo yes || echo NO)"
  [ "$m" = 600 ] && [ "$n" -ge 80 ] && [ "$n" -le 200 ] && [ "$p" = "sk-ant-oat01-" ]
}

extract() {  # stdin: raw terminal log; stdout: the token (one line) or nothing
  /usr/bin/python3 -I -c '
import re,sys
t=sys.stdin.read()
t=re.sub(r"\x1b\[[0-9;?]*[A-Za-z]","",t).replace("\r","")
m=re.search(r"sk-ant-oat01-[A-Za-z0-9_-]*",t)
if not m: sys.exit(1)
tok=m.group(0); rest=t[m.end():]
# a token the terminal wrapped: continuation lines made only of token characters
while True:
    mm=re.match(r"\n([A-Za-z0-9_-]+)(?=\n|$)",rest)
    if not mm or len(tok)>=150: break
    tok+=mm.group(1); rest=rest[mm.end():]
sys.stdout.write(tok)'
}

case "$CMD" in
  capture)
    tokdir; LOG="$(mktemp "$HOME/.config/pka-claude/capture.XXXXXX")"
    echo "Open de link die zo verschijnt in je browser, keur goed, plak de code terug hier."
    if [ "$(uname)" = Darwin ]; then script -q "$LOG" "$REAL" setup-token; else script -q -c "$REAL setup-token" "$LOG"; fi
    if extract < "$LOG" > "$TOKEN_FILE.new" && [ -s "$TOKEN_FILE.new" ]; then
      mv "$TOKEN_FILE.new" "$TOKEN_FILE"; chmod 600 "$TOKEN_FILE"
    else
      rm -f "$TOKEN_FILE.new"; echo "Geen token gevonden in de uitvoer. Gebruik: claude-token.sh store"
    fi
    rm -f "$LOG"; shape ;;
  store)
    tokdir; printf 'Plak het token (je ziet niets): '; read -rs T; echo
    printf %s "$T" | tr -d ' \r\n' > "$TOKEN_FILE.new"; unset T; mv "$TOKEN_FILE.new" "$TOKEN_FILE"; chmod 600 "$TOKEN_FILE"
    shape ;;
  verify)
    shape || exit 1
    H="$(mktemp -d)"
    R=$(HOME="$H" CLAUDE_CODE_OAUTH_TOKEN="$(cat "$TOKEN_FILE")" "$REAL" -p "Antwoord met alleen het woord: ok" --output-format json 2>/dev/null)
    rm -rf "$H"
    printf %s "$R" | /usr/bin/python3 -I -c '
import json,sys
try: d=json.loads(sys.stdin.read())
except Exception: print("verify FAIL: no JSON from claude"); sys.exit(1)
res=str(d.get("result","")).strip().lower()
good=(not d.get("is_error")) and "ok" in res
print("verify %s: is_error=%s reply-len=%d cost=%s" % ("ok" if good else "FAIL", d.get("is_error"), len(res), d.get("total_cost_usd")))
sys.exit(0 if good else 1)' || exit 1
    # does the token keep the claude.ai connectors (mail, calendar) the morning run and the dagploeg use? Login baseline
    # measured 2026-12-20 under launchd: 42 mcp__claude_ai_ tools. A token without them would break those jobs.
    H="$(mktemp -d)"; cd "${VAULT_DIR:-$HOME/mypka-larry/vault}" 2>/dev/null || cd "$HOME"
    C=$(HOME="$H" CLAUDE_CODE_OAUTH_TOKEN="$(cat "$TOKEN_FILE")" "$REAL" -p "Count the tools available to you whose name starts with mcp__claude_ai_ and answer with only that number." --output-format json --model haiku 2>/dev/null \
        | /usr/bin/python3 -I -c 'import json,re,sys
try: print(re.sub(r"\D","",str(json.load(sys.stdin).get("result","")))or 0)
except Exception: print(0)')
    rm -rf "$H"; echo "connectors visible with the token: $C (login baseline 42)"
    [ "${C:-0}" -ge 1 ] || { echo "token has NO claude.ai connectors"; exit 2; } ;;
  adopt)
    if [ "$DRY" = 1 ]; then
      shape; for f in $TARGETS; do
        echo "would patch $BIN_DIR/$f: $(grep -c 'PKA_LARRY_CLAUDE_BIN:-$HOME/.local/bin/claude' "$BIN_DIR/$f") default line(s) -> $BIN_DIR/pka-claude-headless"
      done; echo "would install $BIN_DIR/pka-claude-headless; DRY RUN, nothing changed"; exit 0
    fi
    "$0" verify || { echo "token does not work or lacks the connectors; nothing changed (see the card: keep the login for those jobs)"; exit 1; }
    cp "$HERE/pka-claude-headless" "$BIN_DIR/pka-claude-headless"; chmod 755 "$BIN_DIR/pka-claude-headless"
    for f in $TARGETS; do
      [ -f "$BIN_DIR/$f.pre-pqc" ] || cp -p "$BIN_DIR/$f" "$BIN_DIR/$f.pre-pqc"
      sed -i '' 's#PKA_LARRY_CLAUDE_BIN:-$HOME/.local/bin/claude#PKA_LARRY_CLAUDE_BIN:-$HOME/pka-larry-session/bin/pka-claude-headless#' "$BIN_DIR/$f" 2>/dev/null \
        || sed -i 's#PKA_LARRY_CLAUDE_BIN:-$HOME/.local/bin/claude#PKA_LARRY_CLAUDE_BIN:-$HOME/pka-larry-session/bin/pka-claude-headless#' "$BIN_DIR/$f"
      bash -n "$BIN_DIR/$f" && echo "$f: syntax ok, wrapper refs $(grep -c pka-claude-headless "$BIN_DIR/$f")"
    done
    H="$(mktemp -d)"
    R=$(HOME="$H" "$BIN_DIR/pka-claude-headless" -p "Antwoord met alleen het woord: ok" --output-format json 2>/dev/null); rm -rf "$H"
    printf %s "$R" | grep -q '"is_error":false' && echo "through the wrapper: ok" || { echo "through the wrapper: FAIL (run rollback)"; exit 1; } ;;
  rollback)
    for f in $TARGETS; do [ -f "$BIN_DIR/$f.pre-pqc" ] && cp -p "$BIN_DIR/$f.pre-pqc" "$BIN_DIR/$f" && echo "$f restored"; done
    rm -f "$TOKEN_FILE" "$BIN_DIR/pka-claude-headless"; echo "token file and wrapper removed" ;;
  *) echo "usage: $0 capture|store|verify|adopt [--dry-run]|rollback" >&2; exit 2 ;;
esac
