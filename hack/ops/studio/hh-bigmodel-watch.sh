#!/bin/sh
# pka:summary=Every 5 min: household Ollama :11434 30B+ guard (log scan + /api/ps, unload via keep_alive 0, one silent team alert)
# tsk-2026-11-22-121 (Larry 093452), wq-441 (2026-12-17). Logic and tests: hh-bigmodel-watch.py, test_hh_bigmodel_watch.py.
# Installed next to hh-bigmodel-watch.py in ~/.local/libexec/pka-hh-bigmodel-watch/ (plist unchanged).
# Liveness (Larry 095439): ~/.local/state/pka-hh-bigmodel-watch/health.json {last_run, last_ok, consecutive_failures};
# alert wires.conf rows vdhllmsrv01|hh-bigmodel-watch (jsonfield last_ok, 1200 s) and hh-bigmodel-watch-failing.
exec /usr/bin/python3 -I "$(dirname "$0")/hh-bigmodel-watch.py" "$@"
