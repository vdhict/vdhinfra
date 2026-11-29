# chg-2026-11-28-114 B1 helpers (Argus B1, ev ops/evidence/chg-2026-11-28-114/01)

Counts-only tools. Family bytes are streamed from the pods (`kubectl exec ... cat`) into these scripts on stdin and
never written to disk; term lists live in `~/.config/family-ai-eval/` (mode 600) and are never printed.

- `prompt-controle`, `persona-toegestaan.txt`: Mack's, family-ai-cluster `mack/2026-11-28-testprofielen-cloud` ecad101
  (sha256 9ce9d9362661b53a / a8c6dabf24f74ea2), vendored unchanged.
- `b1_extract.py` candidate live terms; `b1_overlap.py`, `b1_reconcile.py` list reduction (shared template excluded,
  person-note terms never excluded); `b1_check_stdin.py` prompt-controle on stdin; `b1_reconcile_counts.py`,
  `b1_difftokens.py`, `b1_tokclass.py` the 18-vs-2 reconciliation; `b1_bundle_scan.py` term scan of a decrypted bundle.
- `assemble_delivery.py`: builds the test-profile delivery that `hack/family-ai/build-bundle.sh test|test-kind` encrypts.
