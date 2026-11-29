# in-pod: short-lived admin JWT for the EXISTING admin user; read-only DB; no new key/account. Output parsed by caller, never echoed.
import os, sys, sqlite3
from datetime import timedelta
sys.path.insert(0, "/app/backend"); os.chdir("/app/backend")
c = sqlite3.connect("file:/app/backend/data/webui.db?mode=ro", uri=True)
rows = c.execute("select id, role from user where email = ?", (os.environ.get("WEBUI_ADMIN_EMAIL", "").strip(),)).fetchall()
if len(rows) == 1 and rows[0][1] == "admin":
    from open_webui.utils.auth import create_token
    print("OWUI_TOK:" + create_token({"id": rows[0][0]}, expires_delta=timedelta(minutes=int(os.environ.get("MIN", "20")))))
