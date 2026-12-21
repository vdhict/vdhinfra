#!/usr/bin/env python3
"""Rewrite a bare git repo so that no client-term hit is left, replacing each hitting word run by a neutral word.

    python3 -I rewrite_history.py SRC.git DST.git --terms TERMFILE [--filter-dir DIR] [--neutral WORD]

DST.git must not exist. SRC.git is only read. Path of the term file and filter module come from arguments or the
environment (PKA_CLIENT_TERMS, PKA_FILTER_DIR); this file holds no term, name or repo content (the repo is public).

The term list holds keyed digests only, so the hitting words are located by testing word runs (1..MAX_N words, per line)
with client_filter.hits, not looked up. Covered: blob content, commit and tag messages, paths, author, committer and
tagger lines, ref names, all refs (git fast-export | transform | git fast-import). Fail closed: a hit that cannot be
replaced (a quoted path, a binary blob, a run no span explains) or a hit still left in DST in a final rescan removes
DST and exits 2. Output is counts only (AGR-073). Exit 0 = DST clean.
"""
import argparse
import ast
import collections
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys

TOK = re.compile(r"[A-Z]{2,}(?![a-z])|[A-Z]?[^\W\d_A-Z]+|[A-Z]|\d+")
DROP = set(" 	-_.")  # interior separators of a replaced span that may go; any other separator stays (quotes, commas, newlines)


class Rewriter:
    def __init__(self, cf, terms, neutral):
        self.cf, self.terms, self.neutral = cf, terms, neutral
        self.stats = collections.Counter()
        self.unresolved = collections.Counter()
        self.memo = {}
        if self.H(neutral):
            raise SystemExit("neutral word hits the filter")

    def H(self, s):
        return bool(self.cf.hits(s, self.terms))

    def case_like(self, span):
        letters = [c for c in span if c.isalpha()]
        if letters and all(c.isupper() for c in letters):
            return self.neutral.upper()
        if letters and letters[0].isupper():
            return self.neutral.capitalize()
        return self.neutral

    @staticmethod
    def interior(span):
        """What stays of a replaced span: the separators between its words, unless only blanks, hyphens, dots or
        underscores (so quotes, commas, brackets, escapes and line breaks never vanish with the words)."""
        seps = [span[a.end():b.start()] for a, b in zip(list(TOK.finditer(span)), list(TOK.finditer(span))[1:])]
        return "".join(x for x in seps if set(x) - DROP)

    def fix_line(self, line):
        for _ in range(6):
            if not self.H(line):
                return line
            toks = [(m.start(), m.end()) for m in TOK.finditer(line)]
            found = None
            for n in range(1, self.cf.MAX_N + 1):
                spans = [(toks[i][0], toks[i + n - 1][1]) for i in range(len(toks) - n + 1)
                         if self.H(line[toks[i][0]:toks[i + n - 1][1]])]
                if spans:
                    found = spans
                    break
            if not found:
                return None
            out, pos = [], 0
            for s, e in found:
                if s < pos:
                    continue
                out += [line[pos:s], self.case_like(line[s:e]), self.interior(line[s:e])]
                pos = e
                self.stats["spans"] += 1
            out.append(line[pos:])
            line = "".join(out)
        return None if self.H(line) else line

    def fix_text(self, text, kind):
        if not self.H(text):
            return text
        new = []
        for ln in text.split("\n"):
            r = self.fix_line(ln) if self.H(ln) else ln
            if r is None:
                self.unresolved[kind] += 1
                r = ln
            new.append(r)
        out = "\n".join(new)
        for _ in range(3):  # a run that spans lines
            if not self.H(out):
                break
            L = out.split("\n")
            for i in range(len(L)):
                w = "\n".join(L[i:i + 3])
                if self.H(w):
                    f = self.fix_line(w)  # newlines stay: a joined line breaks source files
                    if f is not None:
                        L[i:i + 3] = f.split("\n")
                        break
            out = "\n".join(L)
        if self.H(out):
            self.unresolved[kind] += 1
        return out

    def blob(self, data):
        if data in self.memo:
            return self.memo[data]
        try:
            t = data.decode("utf-8")
        except UnicodeDecodeError:
            if self.H(data.decode("utf-8", "replace")):
                self.unresolved["binary-blob"] += 1
            return data
        n = self.fix_text(t, "blob")
        r = n.encode("utf-8") if n != t else data
        if r != data:
            self.stats["blobs_changed"] += 1
        self.memo[data] = r
        return r

    def message(self, body):
        t = body.decode("utf-8", "replace")
        if not self.H(t):
            return body
        n = self.fix_text(t, "message")
        if n != t:
            self.stats["messages_changed"] += 1
            return n.encode("utf-8")
        return body

    def meta(self, line, kind):
        s = line.decode("utf-8", "replace")
        if not self.H(s):
            return line
        r = self.fix_line(s.rstrip("\n"))
        if r is None:
            self.unresolved[kind] += 1
            return line
        self.stats[kind + "_changed"] += 1
        return (r + "\n").encode("utf-8")

    def path(self, p):
        s = p.decode("utf-8", "replace")
        if p.startswith(b'"'):
            if self.H(s):
                self.unresolved["quoted-path"] += 1
            return p
        if not self.H(s):
            return p
        r = self.fix_line(s)
        if r is None:
            self.unresolved["path"] += 1
            return p
        self.stats["path_changed"] += 1
        return r.encode("utf-8")


def transform(rw, src, dst):
    exp = subprocess.Popen(["git", "-C", src, "fast-export", "--all", "--signed-tags=strip", "--reencode=no",
                            "--use-done-feature"], stdout=subprocess.PIPE)
    imp = subprocess.Popen(["git", "-C", dst, "fast-import", "--quiet", "--force"], stdin=subprocess.PIPE)
    inp, out, ctx = exp.stdout, imp.stdin, "msg"
    while True:
        line = inp.readline()
        if not line:
            break
        if line.startswith(b"data "):
            body = inp.read(int(line.split()[1]))
            nb = rw.blob(body) if ctx == "blob" else rw.message(body)
            out.write(b"data %d\n" % len(nb) + nb)
            continue
        if line.startswith(b"blob"):
            ctx = "blob"
        elif line.startswith((b"commit ", b"tag ", b"reset ")):
            ctx = "msg"
            line = rw.meta(line, "ref")
        elif line.startswith((b"author ", b"committer ", b"tagger ")):
            line = rw.meta(line, "meta")
        elif line.startswith((b"from ", b"merge ")):
            line = rw.meta(line, "ref")
        elif line[:2] == b"M ":
            parts = line.rstrip(b"\n").split(b" ", 3)
            line = b" ".join(parts[:3] + [rw.path(parts[3])]) + b"\n"
        elif line[:2] == b"D ":
            line = b"D " + rw.path(line[2:].rstrip(b"\n")) + b"\n"
        elif line[:2] in (b"R ", b"C "):
            parts = line.rstrip(b"\n").split(b" ", 2)
            line = parts[0] + b" " + rw.path(parts[1]) + b" " + rw.path(parts[2]) + b"\n"
        out.write(line)
    out.close()
    imp.wait()
    exp.wait()
    return exp.returncode, imp.returncode


def git(d, *a):
    return subprocess.run(["git", "-C", d, *a], capture_output=True, check=True).stdout


def rescan(rw, d):
    """Hits left in d, by kind (blobs, messages, authors, paths, refs). Same filter, on the rewritten repo."""
    n = collections.Counter()
    for r in git(d, "for-each-ref", "--format=%(refname)").decode().split():
        n["ref"] += rw.H(r)
    log = git(d, "log", "--all", "-z", "--format=%H%x1f%an <%ae>%x1f%cn <%ce>%x1f%B").decode("utf-8", "replace")
    for e in log.split("\0"):
        f = e.split("\x1f")
        if len(f) >= 4:
            n["message"] += rw.H(f[3])
            n["meta"] += rw.H(f[1]) or rw.H(f[2])
    objs = git(d, "rev-list", "--all", "--objects").decode("utf-8", "replace").splitlines()
    blobs = {}
    for ln in objs:
        sha, _, p = ln.partition(" ")
        if p:
            n["path"] += rw.H(p)
        blobs[sha] = p
    p = subprocess.Popen(["git", "-C", d, "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    for sha in blobs:
        p.stdin.write((sha + "\n").encode())
        p.stdin.flush()
        hdr = p.stdout.readline().split()
        size = int(hdr[2])
        data = p.stdout.read(size + 1)[:size]
        if hdr[1] == b"blob" and rw.H(data.decode("utf-8", "replace")):
            n["blob"] += 1
    p.stdin.close()
    p.wait()
    return {k: v for k, v in n.items() if v}


def parse_regressions(rw, src):
    """.py blobs on any ref tip of src that parse before the rewrite but not after (the rewritten blob is rw.blob of
    the original, the same bytes fast-import got). Returns (checked, broken)."""
    shas = {}
    tips = git(src, "for-each-ref", "--format=%(refname)").decode().split()
    for ref in tips:
        for ln in git(src, "ls-tree", "-r", "-z", ref + "^{tree}").decode("utf-8", "replace").split("\0"):
            meta, _, path = ln.partition("\t")
            f = meta.split()
            if len(f) == 3 and f[1] == "blob" and path.endswith(".py"):
                shas[f[2]] = path
    checked = broken = 0
    for sha in shas:
        data = git(src, "cat-file", "blob", sha)
        try:
            ast.parse(data)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            continue
        checked += 1
        try:
            ast.parse(rw.blob(data))
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            broken += 1
    return checked, broken


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--terms", default=os.environ.get("PKA_CLIENT_TERMS"))
    ap.add_argument("--filter-dir", default=os.environ.get("PKA_FILTER_DIR", os.path.expanduser("~/pka-chase/bin")))
    ap.add_argument("--neutral", default="voorbeeldklant")
    a = ap.parse_args(argv)
    if not a.terms:
        raise SystemExit("--terms (or PKA_CLIENT_TERMS) is required")
    if os.path.exists(a.dst):
        raise SystemExit("dst exists: refusing to overwrite")
    sys.path.insert(0, a.filter_dir)
    spec = importlib.util.spec_from_file_location("client_filter", os.path.join(a.filter_dir, "client_filter.py"))
    cf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cf)
    rw = Rewriter(cf, cf.load_terms(a.terms), a.neutral)
    subprocess.check_call(["git", "init", "-q", "--bare", a.dst])
    rc = transform(rw, a.src, a.dst)
    left = rescan(rw, a.dst) if rc == (0, 0) else {"transfer": 1}
    py_checked, py_broken = parse_regressions(rw, a.src) if rc == (0, 0) else (0, 0)
    if py_broken:
        left = {**left, "py-no-longer-parses": py_broken}
    res = {"py_parse_checked": py_checked, "py_parse_broken": py_broken, "stats": dict(rw.stats), "unresolved": dict(rw.unresolved), "left_after_rescan": left,
           "fastexport_rc": rc[0], "fastimport_rc": rc[1]}
    print(json.dumps(res))
    if rw.unresolved or left or rc != (0, 0):
        shutil.rmtree(a.dst, ignore_errors=True)
        print("FAIL: dst removed (fail closed)", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
