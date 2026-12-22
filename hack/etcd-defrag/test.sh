#!/usr/bin/env bash
# Offline test of check.sh with made-up status output.
set -u
C=$(cd "$(dirname "$0")" && pwd)/check.sh
T=$(mktemp); trap 'rm -f "$T"' EXIT
head='NODE MEMBER DB SIZE IN USE LEADER RAFT INDEX RAFT TERM RAFT APPLIED INDEX LEARNER PROTOCOL STORAGE ERRORS'
row() { echo "172.16.2.$1 $2 240 MB 98 MB (40.00%) $3 $4 $5 $6 false 3.7.4 3.7.0 ${7:-}"; }
fail=0
run() { # name, expected rc, expected text, rows...
  local name=$1 want=$2 text=$3 out rc=0; shift 3
  { echo "$head"; for r in "$@"; do echo "$r"; done; } > "$T"
  out=$(bash "$C" --from "$T" 2>&1) || rc=$?
  if [ "$rc" = "$want" ] && echo "$out" | grep -q -- "$text"; then echo "ok   $name"; else echo "FAIL $name rc=$rc: $out"; fail=1; fi
}
a=$(row 84 id84 id84 5000 25 5000); b=$(row 85 id85 id84 5000 25 5000); c=$(row 86 id86 id84 5000 25 5000)
run healthy 0 "OK order: 172.16.2.85 172.16.2.86 172.16.2.84" "$a" "$b" "$c"
run leader-85 0 "OK order: 172.16.2.84 172.16.2.86 172.16.2.85" "$(row 84 id84 id85 5000 25 5000)" "$(row 85 id85 id85 5000 25 5000)" "$(row 86 id86 id85 5000 25 5000)"
run lagging 1 "lagging(172.16.2.85)" "$a" "$(row 85 id85 id84 5000 25 100)" "$c"
run missing 1 "members=2" "$a" "$b"
run duplicate 1 "members=" "$a" "$b" "$b"
run split-leader 1 "leader" "$a" "$b" "$(row 86 id86 id86 5000 25 5000)"
run foreign-leader 1 "leader" "$(row 84 id84 idX 5000 25 5000)" "$(row 85 id85 idX 5000 25 5000)" "$(row 86 id86 idX 5000 25 5000)"
run terms 1 "terms-differ" "$a" "$b" "$(row 86 id86 id84 5000 26 5000)"
run error 1 "bad-line" "$a" "$(row 85 id85 id84 5000 25 5000 broken)" "$c"

# The snapshot block of the runbook leaves no readable copy when it is interrupted (zsh needs the signal trap).
python3 -I - "$(dirname "$C")/../../docs/runbooks/etcd-defrag.md" <<'PY' || fail=1
import os, shutil, signal, subprocess, sys, tempfile, textwrap, time
doc = open(sys.argv[1]).read()
part = doc[doc.index("Snapshot from a follower"):]
block = textwrap.dedent(part[part.index("```bash\n") + 8:part.index("\n   ```\n")]).replace("<follower>", "10.0.0.1")
assert "trap 'exit 130' INT TERM HUP" in block, "signal trap missing in the runbook"
bad = 0
with tempfile.TemporaryDirectory() as t:
    stub = os.path.join(t, "talosctl")
    open(stub, "w").write('#!/bin/sh\nfor a; do f=$a; done\necho fake > "$f"\necho "$f" > "$MARK"\nexec sleep 20\n')
    os.chmod(stub, 0o755)
    for sh in ("bash", "zsh"):
        if not shutil.which(sh):
            print("skip", sh, "(not installed)")
            continue
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            mark = os.path.join(t, sh + sig.name)
            p = subprocess.Popen([sh, "-c", block], start_new_session=True,
                                 env=dict(os.environ, PATH=t + os.pathsep + os.environ["PATH"], MARK=mark))
            for _ in range(100):
                if os.path.exists(mark) and os.path.getsize(mark):
                    break
                time.sleep(0.1)
            fake = open(mark).read().strip()
            os.killpg(p.pid, sig)
            p.wait(timeout=30)
            time.sleep(0.5)
            gone = not os.path.exists(fake)
            print("ok  " if gone else "FAIL", "no plaintext after", sig.name, "in", sh)
            bad |= not gone
sys.exit(bad)
PY
exit $fail
