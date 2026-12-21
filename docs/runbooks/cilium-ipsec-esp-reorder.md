# Cilium IPsec: does reordering cause XfrmInStateProtoError? (tsk-2026-12-20-144)

One-off measurement, read-only for the nodes and for Cilium. It creates a throwaway namespace and removes it again.

```
hack/ops/pqc-measure-esp-reorder.sh          # prints what it does
hack/ops/pqc-measure-esp-reorder.sh --run    # about 2 minutes; 60 s of about 2.2 Gbit/s between node01 and node02
```

Why a script and not a Job in git: it needs three pods started in order and a load at a chosen moment. The earlier
IPsec and Ceph measurements (`hack/ops/pqc-measure-*.sh`) have the same shape. A Job under Flux would start the load at
merge time and could run again when Flux re-creates it.

## Reading the result

| Last line | Meaning | Next step |
|---|---|---|
| CONFIRMED (deep/errors 0.8 to 1.25) | packets arrive 1024 or more behind; the kernel takes them for the next ESN round and the GCM check fails | try one fq root instead of mq on one sending node, measure again |
| REFUTED (below 0.1) | errors without deep reordering | look at the sequence state per SA (`ip -s xfrm state list nokeys`) and the NIC |
| PARTIAL | both | compare `deep` per SA with `failed` per SA |
| INCONCLUSIVE, INVALID | no burst of errors, too many capture drops, or no ESP seen | run again |

## Limits

- **Order.** tcpdump merges the receive queues, so the order between two SAs is not the decrypt order. The count is per
  SA, where it does not matter: the NIC picks the queue for ESP from the outer source and destination only and RPS is
  off, so one SA stays on one queue and the capture sees the kernel's own order. The script checks both settings at run
  time and marks the result `approximate` when they no longer hold.
- **Outer addresses** are the CiliumInternalIP of each node (`kubectl get ciliumnode`), not the node IP. A filter on the
  node IP captures nothing.
- **The error counter is node-wide**, so all inbound ESP is captured, not only that of the load.
- Counter and capture start and stop a few milliseconds apart. Packets the capture drops can only lower `deep`.
- One run tells about that minute. Errors come in bursts; 0 errors is no result, not a refutation.

Tests of the counting: `python3 -m unittest hack/ops/test_pqc_esp_reorder.py`
