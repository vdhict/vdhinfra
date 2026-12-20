"""Tiny fake of the Cloudflare API pieces cf-rotate.py uses (tests only). Tokens: master/old/helper/scoped."""
import json, sys, uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
TOK = {"MASTER": {"id": "id-master", "kind": "master", "name": "master"},
       "OLDTOKEN": {"id": "id-old", "kind": "scoped", "name": "old-live"},
       "STRAY": {"id": "id-stray", "kind": "scoped", "name": "stray-2024"}}
TUNNEL = {"id": "tun-old", "name": "old-tunnel", "connections": [], "deleted_at": None}
GROUPS = [{"id": "g-zr", "name": "Zone Read", "scopes": ["com.cloudflare.api.account.zone"]},
          {"id": "g-dns", "name": "DNS Write", "scopes": ["com.cloudflare.api.account.zone"]},
          {"id": "g-as", "name": "Account Settings Read", "scopes": ["com.cloudflare.api.account"]},
          {"id": "g-tun", "name": "Cloudflare Tunnel Write", "scopes": ["com.cloudflare.api.account"]}]
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, result=None):
        b = json.dumps({"success": code == 200, "result": result, "errors": [] if code == 200 else [{"code": code}]}).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(b)
    def go(self, method):
        tok = self.headers.get("Authorization", "").replace("Bearer ", "")
        t = TOK.get(tok)
        p = self.path
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        if not t: return self.send(401)
        if p == "/user/tokens/verify": return self.send(200, {"id": t["id"], "status": "active"})
        if t["kind"] == "scoped" and p.startswith("/user/tokens"): return self.send(403)
        if p == "/user/tokens/permission_groups": return self.send(200, GROUPS)
        if p == "/user/tokens" and method == "GET": return self.send(200, [dict(id=v["id"], name=v["name"], status="active") for v in TOK.values()])
        if p == "/user/tokens" and method == "POST":
            assert body["policies"], "no policies"
            val = "TOK" + uuid.uuid4().hex; TOK[val] = {"id": "id-" + val[3:9], "kind": "scoped", "name": body["name"]}
            return self.send(200, {"id": TOK[val]["id"], "value": val})
        if p.startswith("/user/tokens/") and method == "DELETE":
            tid = p.rsplit("/", 1)[1]
            for k in [k for k, v in TOK.items() if v["id"] == tid]: del TOK[k]
            return self.send(200, {"id": tid})
        if p.startswith("/zones?name=") or p.startswith("/zones?per_page"): return self.send(200, [{"id": "zone-1"}])
        if p == "/zones/zone-1": return self.send(200, {"id": "zone-1"})
        if p.startswith("/zones/zone-1/dns_records"): return self.send(200, [])
        if p == "/accounts": return self.send(200, [{"id": "acct-1"}])
        if p.startswith("/accounts/acct-1/cfd_tunnel/tun-old"):
            if method == "DELETE": TUNNEL["deleted_at"] = "now"; return self.send(200, {})
            return self.send(404) if TUNNEL["deleted_at"] else self.send(200, TUNNEL)
        return self.send(404)
    def do_GET(self): self.go("GET")
    def do_POST(self): self.go("POST")
    def do_DELETE(self): self.go("DELETE")
if __name__ == "__main__":
    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
