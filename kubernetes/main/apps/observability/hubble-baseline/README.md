# hubble-baseline (S0, tsk-2026-10-05-017)

Read-only 7 day flow baseline for the R2 audit of tsk-2026-12-20-506 and the allow lists of
docs/design/cluster-segmentation-20261220.md. One pod follows Hubble relay and prints, every 5 minutes, one JSON line per
tuple (src_ns, src_wl, dst_ns, dst_wl, proto, port, dir, verdict, n) plus one run line (`kind=hubble-baseline-run`: flows,
tuples, nodes, lost). Promtail ships it to Loki (retention 14 d). No IP, pod name, label or payload; replies are skipped.

It follows instead of asking afterwards: a node keeps only 4095 flows, 20 seconds on the busiest node (measured
2026-12-21), so a look back of 120 s missed one node of six completely.

Before you build an allow list on it: `nodes` must be 6 and `lost` 0 in the run lines, and there must be about 12 run lines
per hour. Between two windows, and after a restart, up to a few seconds (a restart: one window) is not counted.

Read back (Loki): `{namespace="observability", pod=~"hubble-baseline.*"} | json | kind="hubble-baseline"`.
Remove the app (revert the commit) after 7 days of data. Changes no Cilium, firewall or Talos setting.
