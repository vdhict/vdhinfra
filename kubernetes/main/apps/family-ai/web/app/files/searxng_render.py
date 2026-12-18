"""family-ai searxng settings render (chg-2026-09-26-001, land-12g; wq-451).

Init container. Copies the ConfigMap settings (/opt/family-ai-tmpl/settings.yml)
to /etc/searxng/settings.yml (memory-only emptyDir). wq-451: the braveapi engine
is gone (its key is outside the family budget); this now REFUSES (exit, pod does
not start, the old pod keeps serving) if any engine whose name starts with
"brave" is in the settings, if any engine carries an api_key, or if safe_search
is not 2 or not locked.
"""
import os
import sys

import yaml

SRC, DST = "/opt/family-ai-tmpl/settings.yml", "/etc/searxng/settings.yml"

with open(SRC, encoding="utf-8") as f:
    cfg = yaml.safe_load(f)

keep = ((cfg.get("use_default_settings") or {}).get("engines") or {}).get("keep_only") or []
names = [str(n) for n in keep] + [str(e.get("name", "")) for e in cfg.get("engines", [])]
if any(n.lower().startswith("brave") for n in names):
    sys.exit("searxng-render: a brave engine is configured - refusing (wq-451)")
if any("api_key" in e for e in cfg.get("engines", [])):
    sys.exit("searxng-render: an engine carries an api_key - refusing (wq-451: no paid engine)")
if (cfg.get("search") or {}).get("safe_search") != 2 or "safesearch" not in ((cfg.get("preferences") or {}).get("lock") or []):
    sys.exit("searxng-render: safe_search must be 2 and locked - refusing")

fd = os.open(DST, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o400)
with os.fdopen(fd, "w", encoding="utf-8") as f:
    yaml.safe_dump(cfg, f, sort_keys=False, allow_unicode=True)
print("searxng-render: ok (engines: " + ", ".join(str(n) for n in keep) + "; safe_search 2 locked)")
