#!/usr/bin/env python3
# chg-2026-12-20-022 (tsk-2026-10-30-010, Heph): UniFi zone policy Printer to External BLOCK (cloud off at the network). Usage: apply | check | undo.
# apply snapshots all policies to ~/.team-work, creates the policy (copy of Printer: block rest of Gateway with destination External), reads the printer back over the Mini path (HTTP 200) and deletes the policy again if that fails. The API key is read from the key file, never printed.
import json, os, subprocess, sys, time, copy
key = open(os.path.expanduser("~/Code/homelab-migration/config/unifi-api-key")).read().strip()
BASE = "https://172.16.2.1"
def call(method, path, body=None):
    cfg = 'header = "X-API-KEY: %s"\nheader = "Content-Type: application/json"\n' % key
    if body is not None:
        cfg += "data = %s\n" % json.dumps(json.dumps(body))
    out = subprocess.run(["curl","-sk","--max-time","25","-K","-","-X",method,"-w","\n%{http_code}",BASE+path],input=cfg,capture_output=True,text=True).stdout
    raw,_,code = out.rpartition("\n")
    try: return int(code), (json.loads(raw) if raw.strip() else None)
    except ValueError: return int(code or 0), raw[:200]
P = "/proxy/network/v2/api/site/default/firewall-policies"
NAME = "Printer: block Internet (cloud uit, chg-2026-12-20-022)"
EXT = "d70cada6-fa04-481b-860f-e73cb91e37b7"
def printer_ok():
    p = subprocess.run(["curl","-s","-m","8","-o","/dev/null","-w","%{http_code}","http://172.16.7.10:7125/printer/info"],capture_output=True,text=True)
    return p.stdout.strip()
mode = sys.argv[1]
st, pol = call("GET", P)
cur = [x for x in pol if x.get("name") == NAME]
if mode == "apply":
    json.dump(pol, open(os.path.expanduser("~/.team-work/heph-fw-before-chg-2026-12-20-022.json"), "w"))
    if cur:
        print("already present", cur[0]["_id"]); sys.exit(0)
    tpl = next(x for x in pol if x.get("name") == "Printer: block rest of Gateway")
    body = {k: v for k, v in copy.deepcopy(tpl).items() if k not in ("_id", "hits", "last_hit", "index")}
    body["name"] = NAME
    body["destination"]["zone_id"] = EXT
    print("printer before:", printer_ok())
    st, r = call("POST", P, body)
    print("POST", st, (r or {}).get("_id") if isinstance(r, dict) else r)
    time.sleep(20)
    ok = printer_ok()
    print("printer after (Mini to U1 /printer/info):", ok)
    if ok != "200":
        pid = r["_id"]; print("ROLLBACK", call("DELETE", P + "/" + pid)[0])
        sys.exit(1)
elif mode == "undo":
    for x in cur:
        print("DELETE", call("DELETE", P + "/" + x["_id"])[0])
elif mode == "check":
    for x in cur:
        print("policy", x["_id"], "enabled", x["enabled"], "action", x["action"], "index", x.get("index"), "hits", x.get("hits"), "last_hit", x.get("last_hit"))
    print("printer:", printer_ok())
