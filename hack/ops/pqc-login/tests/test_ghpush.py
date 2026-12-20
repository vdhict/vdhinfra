"""gh_push reads the wrapper's last line ('git exit N'): the wrapper itself always exits 0 (tests only)."""
import os, stat, sys, tempfile
d = tempfile.mkdtemp()
os.environ["PQ_STATE"] = d + "/st"; os.environ["PQ_REPO"] = d + "/repo"
os.makedirs(d + "/repo/hack/ops")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import pqclib as L
w = d + "/repo/hack/ops/gh-app-push.sh"
for code, want in ((0, True), (1, False)):
    open(w, "w").write("#!/bin/bash\necho 'token minted, length 40'\necho 'remote: x'\necho 'git exit %d'\nexit 0\n" % code)
    ok, why = L.gh_push(d, "origin", "HEAD:main")
    assert ok is want, (code, ok)
assert not hasattr(L, "gh_refresh")
print("test_ghpush ok")
