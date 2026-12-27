# pqc-probe: weekly post-quantum probe for the home network

Measures, from the Mac Mini (a device on the LAN), whether every endpoint in `endpoints.tsv` still negotiates a
post-quantum hybrid key exchange. Design: `docs/design/pqc-inner-paths-20261203.md` section 6.

## Files

- `pqc_probe.py`: the probe (python3 stdlib only, run as `/usr/bin/python3 -I`, Python 3.9 compatible).
- `endpoints.tsv`: what to probe.
- `test_pqc_probe.py`: offline unit tests.
- `com.sander.pka-pqc-probe.plist`: the launchd job (Monday 10:00 local). Not installed by this repo.
- `probe.sh`: the manual one-shot used for the 2026-12-03 evidence. Kept for ad-hoc use.

## endpoints.tsv

Tab separated, `#` comments, columns: `name host port sni expect note`. `sni` is `-` when none (always `-` for ssh).

| expect | kind | passes when | alerts when |
|---|---|---|---|
| `pq` | tls | default offer and an ML-KEM-only handshake (`-groups X25519MLKEM768`) both negotiate `X25519MLKEM768` | anything else |
| `classic-accepted` | tls | TLS works, no ML-KEM group | it becomes PQ-capable, or TLS or the port is gone |
| `plain` | tls | port open, no TLS | TLS appears or the port closes |
| `ssh-pq` | ssh | kex is `mlkem768x25519-sha256` or `sntrup761x25519-sha512`, and a second run forcing `mlkem768x25519-sha256` works | anything else |
| `ssh-classic-accepted` | ssh | ssh answers with a non-PQ kex | the kex becomes PQ, or ssh is gone |

Add an endpoint: append one row, run `--dry-run`, commit. No code change. Several names may share a host and port with
different SNI (see `nas-dsm-envoy`). Names must be unique: the name is the card scope.

## How a run goes

1. Quiet hours: between 23:00 and 07:00 local time it exits 3 and probes nothing, unless `--force` (AGR-074).
2. Control port `172.16.2.241:443` first. Closed: verdict `BLIND`, one deviation notice, no per-endpoint verdicts, no cards.
3. Tooling: `/opt/homebrew/bin/openssl` must be 3.5 or newer and local `ssh` must offer `mlkem768x25519-sha256`. If not,
   that is a deviation, never a pass.
4. Endpoints probed in parallel (6 threads) with `nc`, `openssl s_client` and `ssh` (no Python sockets: macOS local network privacy).
5. Discovery (skip with `--no-discovery`): `kubectl get svc -A -o json`, every LoadBalancer IP and port not covered by a row
   (host and port, or host alone for TLS-ish ports) is reported `UNCLASSIFIED` with the measured TLS group. That is a
   warning only (no card, exit 0): classify it by adding a row. If kubectl fails that is a deviation, `discovery unavailable`.
6. Output: a table, plus write-once evidence `ops/evidence/pqc-probe/<YYYYMMDDTHHMMZ>.txt` (fixed fields: name, host:port,
   kind, expect, observed, verdict; no tokens). `--evidence-dir` overrides the directory; a clash gets a `-2` suffix.

Exit codes: 0 all pass, 1 any deviation, 3 refused (quiet hours), 2 bad endpoints file.

## Cards and push (only when not `--dry-run`)

- Each failing endpoint (and tooling or discovery problem) is POSTed to alert-cards (`http://172.16.2.201:9877/alertmanager`,
  Alertmanager v4 webhook) with labels `alertname=PqcProbeRegression`, `severity=warning`, `cause=pqc-regression`,
  `cause_scope=<endpoint name>`. One card per scope; repeats add nothing. Token: `~/.config/pka-alert/cards-token`, sent
  through a curl config on stdin, never printed or logged. Card format: `~/pka-alert/cards/README.md`.
- State `~/.local/state/pqc-probe/state.json` (mode 600) lists scopes that failed last run. A scope that passes again gets a
  `status: resolved` POST, which adds an Updates line to its card (the owner closes it).
- A dead or refusing card endpoint is itself a deviation (exit 1); the state is kept so the resolve is retried next run.
- Push: on any deviation, `~/pka-alert/bin/pka-alert --info pqc-probe ...` (low priority, no sound). Skipped if the tool is absent.
  `--no-push` suppresses it. The change-log line is the launchd wrapper's job.

## Tailnet check (`--tailnet`)

Reads the local tailscaled counters with `tailscale debug metrics` and adds one row `tailnet-wireguard` (kind `tailnet`,
expect `hybrid`): the sum of `wireguard_handshake_hybrid_{initiator,responder}_completed` against the classic
`wireguard_handshake_{initiator,responder}_completed`. Any classic handshake counted: `classic` (FAIL). Hybrid only: PASS.
A stopped tailscaled, a missing counter, a missing binary or no handshake counted yet is `not measurable` (ERROR, a
deviation), never a pass. The counters count since tailscaled started, so the verdict is on the increase since the previous run (baseline in the state file; a run without a new handshake is never a pass). The baseline holds the start time of tailscaled (`ps`). A changed start time, or a counter below its stored value, gives RESTART (a deviation; FAIL when classic handshakes outside the exception were counted), never PASS, and a new baseline. A baseline without a start time counts as restarted only when tailscaled started after that baseline was written; with neither a readable start time nor a readable `at` it counts as restarted. A first run (no usable baseline) is ERROR, never PASS. No readable start time is ERROR and keeps the old baseline.

With `--tailnet-canary NAME` the probe runs `tailscale ping --tsmp -c 1 --timeout 10s NAME` between the two start
time checks, before reading the counters. The weekly run uses `hs-canary` to trigger a handshake with a known hybrid
peer even on a quiet tailnet. A failed ping appears in the row and leaves the verdict to the counters.

The probe reads peers from `tailscale status --json` and looks up each with `tailscale whois --json IP`. The row
lists the first DNS label and version for peers below 1.106.4 or with an unreadable version. With no classic
handshakes this is information only. `--tailnet-allow-classic NAME@YYYY-MM-DD`
tolerates classic handshakes (only while hybrid ones exist) for one named old client through that date. An unreadable
peer list or any other old or unreadable peer means FAIL on classic handshakes, including after a restart. The counters are per
daemon, so the exception cannot prove the classic ones are that client's, and the row says so. After the date it is FAIL
again. Remove the option when the client is updated.

## Options

`--endpoints FILE`, `--dry-run` (no card, no push, no state change; evidence only if `--evidence-dir` is given), `--force`,
`--no-discovery`, `--card-url URL`, `--token-file FILE`, `--evidence-dir DIR`, `--state-file FILE`, `--no-push`, `--tailnet`, `--tailnet-canary NAME`, `--tailnet-allow-classic`.

## Run

    /usr/bin/python3 -I hack/pqc-probe/pqc_probe.py --dry-run --force --evidence-dir /tmp/pqc-probe-ev
    /usr/bin/python3 -I -m unittest discover -s hack/pqc-probe -p 'test_*.py'

Load the job (Argus review first, AGR-109): copy the plist to `~/Library/LaunchAgents/` and `launchctl bootstrap gui/$(id -u) ...`.

## Deployment (Mini)

The repo is the source. deploy-to-mini.sh (run on the Mini) copies pqc_probe.py and endpoints.tsv to ~/pka-pqc-probe, runs the tests, and loads the LaunchAgent (Mondays 10:00). Evidence goes to ~/.local/state/pqc-probe/evidence (not into the repo), cards via the alert-cards endpoint, state in ~/.local/state/pqc-probe/state.json. Log: ~/Library/Logs/pka-pqc-probe.log.

## Cluster-inside companion

The probe sees the LAN edge only. Inside the cluster (Cilium IPsec, Ceph msgr2, Envoy to hostNetwork backends) use hack/ops/pqc-residual-check.sh (read-only, tests in hack/ops/test-pqc-residual-check.sh). Scheduled weekly by `pqc_residual_weekly.py` (see below). See docs/design/pqc-residual-gaps-20261221.md.

## Weekly residual check (tsk-2026-12-23-113)

`com.sander.pka-pqc-residual.plist` (Monday 10:20, through `mini-host`) runs `pqc_residual_weekly.py`, which runs the check with the newest mise kubectl and the Mini's own kubeconfig. A FAIL, a timeout (600 s) or a missing script posts an alert card (`alertname=PqcResidualRegression`, `cause_scope=residual-check`) and one silent push; the first PASS afterwards posts `resolved`. Log: `~/Library/Logs/pka-pqc-residual.log`. Deploy: `deploy-residual-to-mini.sh` on the Mini, after the Argus review. A changed accepted list takes effect after a new deploy.

Why not a cluster CronJob: the check needs `pods/exec` on the Cilium agents (kube-system) and on the Ceph tools pod, so a CronJob would add a standing ServiceAccount with those rights. This job adds no right that the Mini does not already have. Not covered: a job that never starts (Mini off, `mini-host` ssh broken) gives no signal.
