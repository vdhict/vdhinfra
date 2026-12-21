# hubble-baseline (S0, tsk-2026-10-05-017)

Read-only 7 day flow baseline for the R2 audit of tsk-2026-12-20-506 and the allow lists of
docs/design/cluster-segmentation-20261220.md. Every 2 minutes a CronJob asks Hubble relay for one aligned 120 s window and
prints one JSON line per tuple (src_ns, src_wl, dst_ns, dst_wl, proto, port, dir, verdict, n) plus one run line
(`kind=hubble-baseline-run`, flows, tuples). Promtail ships it to Loki (retention 14 d). No IP, pod name, label or payload;
reply packets skipped. The node ring buffer (about 4 min at 16 flows/s per node) bounds the window; a missed run is a gap in
the counts, not an error.

Read back (Loki): `{namespace="observability", pod=~"hubble-baseline.*"} | json | kind="hubble-baseline"`.
Remove the app (revert the commit) after 7 days of data. Changes no Cilium, firewall or Talos setting.
