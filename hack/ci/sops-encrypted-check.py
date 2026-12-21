#!/usr/bin/env python3
"""Fail when a SOPS file is not really encrypted (tsk-2026-12-21-106). Needs no key and never decrypts.

gitleaks skips *.sops.yaml on purpose, so this is the check that a plaintext secret committed under that name cannot
pass. Files checked: every tracked file whose name is <x>.sops.<ext> plus every file a .sops.yaml creation_rule
path_regex matches (re.search, first matching rule wins, as sops does). Per file:
  - the file parses (yaml, json, binary json, env; anything else fails closed), no duplicate keys, no empty file;
  - every document has a sops block with a mac (an ENC[...] string) and at least one recipient (age, kms, pgp,
    gcp_kms, azure_kv, hc_vault);
  - every scalar the rule's encrypted_regex covers (whole file when the rule has none) is an ENC[...] string;
    the file's own encrypted_regex counts too (a value either regex covers must be encrypted);
  - keys ending _unencrypted (the sops default suffix) are exempt as sops does; the other options that exempt keys
    (unencrypted_regex, encrypted_suffix, a non-default unencrypted_suffix, *_comment_regex) fail closed.
Exceptions: hack/ci/sops-encrypted-exceptions.txt, one repo path per line, '#' starts a comment (give the reason).
Output: file path and key path only, never a value (parser errors are reduced to class and line). Exit 1 on any failure.
Usage: sops-encrypted-check.py [repo_root]
"""
import json
import os
import re
import subprocess
import sys

import yaml

ENC = re.compile(r"ENC\[AES256_GCM,data:[A-Za-z0-9+/=]*,iv:[A-Za-z0-9+/=]+,tag:[A-Za-z0-9+/=]+,type:[a-z]+\]")
RECIPIENTS = ("age", "kms", "pgp", "gcp_kms", "azure_kv", "hc_vault")
DEFAULT_SUFFIX = "_unencrypted"  # sops writes this itself when the rule has no encrypted_regex
FORBIDDEN = ("unencrypted_regex", "encrypted_suffix", "unencrypted_comment_regex",
             "encrypted_comment_regex")
NAMED = re.compile(r"^.+\.sops\.[^./]+$")


class Dup(Exception):
    pass


class Loader(yaml.SafeLoader):
    pass


def _map(loader, node):
    seen = set()
    for k, _ in node.value:
        key = loader.construct_object(k)
        if key in seen:
            raise Dup("duplicate key")
        seen.add(key)
    return loader.construct_mapping(node)


Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _map)


def short(k):
    s = str(k)
    return s if len(s) <= 60 else s[:57] + "..."


def is_enc(v):
    return isinstance(v, str) and ENC.fullmatch(v) is not None


def walk(node, enc, regexes, path, out):
    """sops semantics: a key matching an encrypted_regex encrypts its whole subtree."""
    if isinstance(node, dict):
        for k, v in node.items():
            here = path + [short(k)]
            if str(k).endswith(DEFAULT_SUFFIX):
                continue  # sops leaves *_unencrypted keys in the clear by design
            walk(v, enc or any(r.search(str(k)) for r in regexes), regexes, here, out)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            walk(v, enc, regexes, path[:-1] + [path[-1] + "[%d]" % i] if path else ["[%d]" % i], out)
    elif enc and node is not None and not is_enc(node):
        out.append(".".join(path) or "(root)")


def check_meta(meta, out):
    if not isinstance(meta, dict):
        out.append("sops: not a mapping")
        return
    if not is_enc(meta.get("mac")):
        out.append("sops.mac: missing or not an ENC value")
    if not any(meta.get(r) for r in RECIPIENTS):
        out.append("sops: no recipient")
    if meta.get("unencrypted_suffix") not in (None, DEFAULT_SUFFIX):
        out.append("sops.unencrypted_suffix: not the sops default, fails closed")
    for f in FORBIDDEN:
        if meta.get(f):
            out.append("sops.%s: unsupported, fails closed" % f)


def check_doc(doc, rule_re, out):
    if not isinstance(doc, dict):
        out.append("(document): not a mapping")
        return
    meta = doc.get("sops")
    check_meta(meta, out)
    regexes = []
    if rule_re:
        regexes.append(re.compile(rule_re))
    own = meta.get("encrypted_regex") if isinstance(meta, dict) else None
    if own:
        try:
            regexes.append(re.compile(str(own)))
        except re.error:
            out.append("sops.encrypted_regex: invalid")
    body = {k: v for k, v in doc.items() if k != "sops"}
    if not body:
        out.append("(document): no data besides sops")
    bad = []
    if regexes:
        walk(body, False, regexes, [], bad)
    else:
        walk(body, True, [], [], bad)
    out.extend("%s: plaintext value" % b for b in bad)


def check_env(text, rule_re, out):
    mac, rec, n = False, False, 0
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        if "=" not in line:
            out.append("line %d: not KEY=VALUE" % (n + 1))
            n += 1
            continue
        k, v = line.split("=", 1)
        n += 1
        if k == "sops_mac":
            mac = is_enc(v)
        elif k.startswith("sops_"):
            if re.match(r"sops_(age|kms|pgp|gcp_kms|azure_kv|hc_vault)__list_\d+__map_(recipient|arn|fp|resource_id|vault_url|vault_address)$", k) and v:
                rec = True
        elif not is_enc(v):
            out.append("%s: plaintext value" % short(k))
    if not mac:
        out.append("sops_mac: missing or not an ENC value")
    if not rec:
        out.append("sops: no recipient")


def check_file(path, rule_re):
    out = []
    try:
        raw = open(path, "rb").read()
        text = raw.decode("utf-8")
    except Exception as e:
        return ["unreadable: %s" % type(e).__name__]
    if not text.strip():
        return ["empty file"]
    ext = path.rsplit(".", 1)[-1].lower()
    try:
        if ext in ("yaml", "yml"):
            docs = list(yaml.load_all(text, Loader=Loader))
        elif ext == "json":
            docs = [json.loads(text)]
        elif ext == "env":
            check_env(text, rule_re, out)
            return out
        else:
            return ["unsupported format .%s, fails closed" % ext]
    except Dup:
        return ["duplicate key, fails closed"]
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        return ["unparsable yaml (%s%s)" % (type(e).__name__, " line %d" % (mark.line + 1) if mark else "")]
    except Exception as e:
        return ["unparsable (%s)" % type(e).__name__]
    if not docs:
        return ["no documents"]
    for i, d in enumerate(docs):
        sub = []
        check_doc(d, rule_re, sub)
        out.extend((("doc %d: " % (i + 1)) if len(docs) > 1 else "") + s for s in sub)
    return out


def tracked(root):
    try:
        r = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True, check=True)
        return [p for p in r.stdout.decode().split("\0") if p]
    except Exception:
        found = []
        for d, ds, fs in os.walk(root):
            ds[:] = [x for x in ds if x != ".git"]
            found += [os.path.relpath(os.path.join(d, f), root) for f in fs]
        return found


def main(root):
    cfg = os.path.join(root, ".sops.yaml")
    try:
        rules = yaml.load(open(cfg).read(), Loader=Loader).get("creation_rules") or []
        rules = [(re.compile(r["path_regex"]), r.get("encrypted_regex")) for r in rules if r.get("path_regex")]
    except Exception as e:
        print(".sops.yaml: unreadable or invalid (%s), fails closed" % type(e).__name__)
        return 1
    exc = set()
    ep = os.path.join(root, "hack/ci/sops-encrypted-exceptions.txt")
    if os.path.exists(ep):
        for line in open(ep):
            line = line.split("#", 1)[0].strip()
            if line:
                exc.add(line)
    checked = fails = 0
    for rel in sorted(tracked(root)):
        base = os.path.basename(rel)
        if base == ".sops.yaml":
            continue
        rule = next((r for r in rules if r[0].search(rel)), None)
        if not (NAMED.match(base) or rule):
            continue
        if rel in exc:
            print("skip (documented exception): %s" % rel)
            continue
        checked += 1
        problems = [] if rule else ["no .sops.yaml creation_rule matches this path"]
        problems += check_file(os.path.join(root, rel), rule[1] if rule else None)
        for p in problems:
            print("FAIL %s: %s" % (rel, p))
        fails += bool(problems)
    print("sops-encrypted-check: %d files checked, %d failed" % (checked, fails))
    if checked == 0:
        print("no SOPS file found at all, fails closed")
        return 1
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")))
