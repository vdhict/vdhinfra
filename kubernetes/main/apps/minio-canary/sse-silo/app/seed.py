import base64
import os
import secrets
from pathlib import Path

os.umask(0o077)
keys = Path("/keys")
(keys / "root").mkdir()
(keys / "root/user").write_text(secrets.token_hex(10))
(keys / "root/password").write_text(secrets.token_hex(20))
(keys / "MINIO_KMS_SECRET_KEY").write_bytes(b"canary-key:" + base64.b64encode(os.urandom(32)))
