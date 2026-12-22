#!/usr/bin/env -S python3 -I
"""Compare one Hermes profile's config bundle between two commits, in memory only (tsk-2026-12-22-148).

    hack/family-ai/vergelijk-bundel.py <old-commit> <new-commit> <1|2|3|4|test|test-kind> [--bron <dir>]

Run it from the main checkout, on branch main, with the reviewed version of this script: it refuses a linked worktree,
another branch, or a copy that differs from origin/main. Both bundles are read with `git show`, so a commit from a pull
request can be compared without running anything from that pull request.

`sops -d` runs through a pipe and the tarball is read in memory: nothing is written to disk and nothing is extracted.
Refused, with the same rules as seed-once.sh or stricter: links and other special members, `..`, absolute paths,
duplicate names, names outside config.yaml | SOUL.md | SHA256SUMS | plugins/**, .env and auth.json, a wrong bundle hash,
and a SHA256SUMS that is wrong or does not cover exactly the files present. A committed file with more than one YAML
document is refused before decryption (sops only reads the first, the cluster gets them all), and each side must be
`kind: Secret` with the bundle's name. The rest of the Secret (apiVersion, metadata, type) is compared too.

Output per file: name, gelijk/anders/nieuw/weg, and whether mode and owner are equal. This repo is public and private
files are guessable from a hash, so a hash (8 characters) is shown only for plugins/**/*.py and plugin.yaml; every other
file, config.yaml and SOUL.md included, only gets gelijk or anders. A private file whose name is not on a fixed list is
shown as "prive bestand N". Output with hashes does not belong in the public repo or in a pull request. Errors are fixed
sentences: no sops output, no content, no paths.

--bron: a directory with plugins/ in it (a delivery's profiel-<n>/, or hack/family-ai). Every code file in the new
bundle must be byte for byte equal to the one there, and every code file there (tests aside) must be in the bundle.

Exit 0: equal. 1: a difference (between the bundles, or with --bron). 2: error or --help, nothing compared.
"""
import argparse
import base64
import gzip
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SELF = 'hack/family-ai/vergelijk-bundel.py'
PROFILES = ('1', '2', '3', '4', 'test', 'test-kind')
SUMS = 'SHA256SUMS'
SECRET = 'family-ai-hermes-profiel-bundle'
TOP_PRIVATE = {'config.yaml', 'SOUL.md'}
PLUGIN_PRIVATE = {'instellingen.json', 'teksten.json', 'config.json', 'collectie.yaml'}
# every line break YAML knows, and the document markers at the start of a line
BREAK = re.compile('\r\n|[\r\n\x85\u2028\u2029]')
MARK = re.compile(r'(?:---|\.\.\.)(?:[ \t]|\Z)')
KEYS = {'bundle.tar.gz', 'bundle.tar.gz.sha256'}
MAX_TAR = 64 * 1024 * 1024
COMMIT = re.compile(r'[0-9a-f]{7,40}\Z')
NAME = re.compile(r'(?:config\.yaml|SOUL\.md|SHA256SUMS|plugins(?:/[A-Za-z0-9._-]+)*)\Z')
CODE = re.compile(r'plugins/(?:.+/)?(?:[^/]+\.py|plugin\.yaml)\Z')
SUM_LINE = re.compile(r'([0-9a-f]{64}) [ *](?:\./)?([^\n]+)\Z')


class Fout(Exception):
    """An error with a fixed text that is safe to print."""


def need(ok, why):
    if not ok:
        raise Fout(why)


def git(*args):
    """stdout of git in this repo, or None on failure. GIT_* from the caller cannot point it at another repo."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    p = subprocess.run(['git', '-C', str(ROOT), *args], capture_output=True, env=env)
    return p.stdout if p.returncode == 0 else None


def show(ref, path):
    # --no-textconv: a sops diff driver in the local git config must never decrypt here
    return git('show', '--no-textconv', f'{ref}:{path}')


def check_place():
    dirs = git('rev-parse', '--path-format=absolute', '--git-dir', '--git-common-dir')
    need(dirs, 'geen git-checkout')
    git_dir, common = dirs.decode().splitlines()
    need(git_dir == common, 'draai dit vanuit de hoofdcheckout, niet vanuit een worktree')
    need(git('symbolic-ref', '--short', 'HEAD') == b'main\n', 'de hoofdcheckout staat niet op main')
    need(show('refs/remotes/origin/main', SELF) == Path(__file__).resolve().read_bytes(),
         'dit script is niet gelijk aan de versie op origin/main')


def check_one_document(enc, which):
    """sops reads only the first YAML document, kubectl kustomize applies them all. Strict on purpose: the only
    marker allowed is a bare '---' before any content."""
    try:
        text = enc.decode('utf-8')
    except UnicodeDecodeError:
        text = None
    need(text is not None and '\0' not in text and '\ufeff' not in text, f'de {which} bundel is geen gewone UTF-8-tekst')
    started = False
    for line in BREAK.split(text):
        if MARK.match(line):
            need(not started and line.rstrip(' \t') == '---', f'meer dan een YAML-document in de {which} bundel')
            started = True
        elif line.strip() and not line.lstrip().startswith('#'):
            started = True


def decrypt(enc, which):
    try:
        p = subprocess.run(['sops', '-d', '--input-type', 'yaml', '--output-type', 'json', '/dev/stdin'],
                           input=enc, capture_output=True, cwd=ROOT, timeout=120)
    except FileNotFoundError:
        raise Fout('sops staat niet op PATH') from None
    except subprocess.TimeoutExpired:
        raise Fout(f'sops gaf geen antwoord ({which} bundel)') from None
    need(p.returncode == 0, f'sops faalde op de {which} bundel, exitcode {p.returncode}')
    return p.stdout


def member_name(raw):
    name = raw[2:] if raw.startswith('./') else raw
    parts = name.split('/')
    need(not raw.startswith('/'), 'absoluut pad in de bundel')
    need('..' not in parts, "'..' in een pad in de bundel")
    need(NAME.match(name) and '.' not in parts and not {'.env', 'auth.json'} & set(parts),
         'naam buiten de toegestane lijst in de bundel')
    return name


def read_tar(raw):
    """{name: (content or None for a directory, (mode, uid, gid, uname, gname))}, everything checked."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as z:
            plain = z.read(MAX_TAR + 1)
        need(len(plain) <= MAX_TAR, 'bundel is te groot')
        with tarfile.open(fileobj=io.BytesIO(plain), mode='r:') as t:
            out = {}
            for m in t:
                need(m.type in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE),
                     'link of ander bijzonder bestand in de bundel')
                name = member_name(m.name)
                need(name not in out, 'dubbele naam in de bundel')
                need(m.isdir() == (name == 'plugins') or name.startswith('plugins/'),
                     'bestand en map verwisseld in de bundel')
                out[name] = (None if m.isdir() else t.extractfile(m).read(),
                             (m.mode, m.uid, m.gid, m.uname, m.gname))
            # tarfile stops silently at a damaged header; whatever follows would then go unseen
            need(not plain[t.offset:].strip(b'\0'), 'onleesbare gegevens achter in de bundel')
    except (tarfile.TarError, OSError, EOFError, ValueError):
        raise Fout('de bundel is geen leesbaar tar.gz-bestand') from None
    return out


def check_sums(files):
    need(files.get(SUMS, (None,))[0] is not None, 'SHA256SUMS ontbreekt in de bundel')
    want = {}
    for line in files[SUMS][0].decode('ascii', 'replace').splitlines():
        m = SUM_LINE.match(line)
        need(m and m[2] not in want, 'SHA256SUMS is onleesbaar of noemt een bestand dubbel')
        want[m[2]] = m[1]
    got = {n: hashlib.sha256(d).hexdigest() for n, (d, _) in files.items() if d is not None and n != SUMS}
    need(want.keys() == got.keys(), 'SHA256SUMS dekt niet precies de bestanden in de bundel')
    need(want == got, 'SHA256SUMS klopt niet met de inhoud')


def load(commit, profile, which):
    need(COMMIT.match(commit) and git('rev-parse', '--verify', '--quiet', commit + '^{commit}'),
         f'de {which} commit bestaat niet (geef een hash van 7 tot 40 tekens)')
    enc = show(commit, f'kubernetes/main/apps/family-ai/hermes/profiel-{profile}/bundle.sops.yaml')
    need(enc is not None, f'geen bundel voor dit profiel in de {which} commit')
    check_one_document(enc, which)
    try:
        doc = json.loads(decrypt(enc, which))
        # stringData would win over data in the cluster, so it may not be there at all
        need('stringData' not in doc and set(doc['data']) == KEYS, f'onverwachte velden in de {which} bundel')
        raw, outer = (base64.b64decode(doc['data'][k], validate=True) for k in sorted(KEYS))
    except (ValueError, KeyError, TypeError):
        raise Fout(f'de {which} bundel heeft niet de verwachte vorm') from None
    meta = doc.get('metadata')
    need(doc.get('kind') == 'Secret' and isinstance(meta, dict) and meta.get('name') == SECRET,
         f'de {which} bundel is niet het verwachte Secret (soort of naam klopt niet)')
    need(outer.split()[:1] == [hashlib.sha256(raw).hexdigest().encode()], f'de bundelhash klopt niet ({which} bundel)')
    try:
        files = read_tar(raw)
        check_sums(files)
    except Fout as e:
        raise Fout(f'{which} bundel: {e}') from None
    return files, {k: v for k, v in doc.items() if k != 'data'}


def short(data):
    return hashlib.sha256(data).hexdigest()[:8]


def source_bytes(base, name):
    """Content of a source file, or None when it is not there. Links are refused."""
    p = base
    for part in name.split('/'):
        p = p / part
        try:
            mode = p.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            return None
        need(not stat.S_ISLNK(mode), 'link in de bronmap')
    return p.read_bytes() if stat.S_ISREG(mode) else None


def source_code_names(base):
    def stop(_):
        raise Fout('de bronmap is niet leesbaar')
    names = set()
    for d, dirs, files in os.walk(base / 'plugins', onerror=stop):
        dirs[:] = [x for x in dirs if x != '__pycache__']
        need(not any(os.path.islink(os.path.join(d, x)) for x in dirs), 'link in de bronmap')
        for f in files:
            name = (Path(d) / f).relative_to(base).as_posix()
            if CODE.match(name) and not f.startswith('test_'):
                need(NAME.match(name), 'onverwachte bestandsnaam in de bronmap')
                names.add(name)
    return names


def labels(names):
    """{name: what may be printed}. Code names are public; a private name only when it is on the fixed list."""
    plugins = {n.rsplit('/', 1)[0] for n in names if CODE.match(n)}
    dirs = {'/'.join(d.split('/')[:i + 1]) for d in plugins for i in range(d.count('/') + 1)}
    out, hidden = {}, 0
    for name in sorted(names):
        parent, _, leaf = name.rpartition('/')
        if (CODE.match(name) or name in (SUMS, 'plugins') or name in TOP_PRIVATE or name in dirs
                or (leaf in PLUGIN_PRIVATE and parent in plugins)):
            out[name] = name
        else:
            hidden += 1
            out[name] = f'prive bestand {hidden}'
    return out


def compare(old, new, base):
    lines, count, rights, source_bad = [], dict.fromkeys(('gelijk', 'anders', 'nieuw', 'weg'), 0), 0, 0
    label = labels(old.keys() | new.keys())
    for name in sorted(old.keys() | new.keys()):
        a, b = old.get(name), new.get(name)
        if name == SUMS:  # its content follows from the other files and holds hashes of private ones
            same = a[1] == b[1]
            rights += not same
            lines.append(f'{name}: klopt in beide bundels, rechten en eigenaar {"gelijk" if same else "anders"}')
            continue
        status = 'nieuw' if a is None else 'weg' if b is None else 'gelijk' if a[0] == b[0] else 'anders'
        count[status] += 1
        line = f'{label[name]}: {status}'
        if a and b:
            rights += a[1] != b[1]
            line += f', rechten en eigenaar {"gelijk" if a[1] == b[1] else "anders"}'
        if CODE.match(name):
            hashes = [short(x[0]) for x in (a, b) if x and x[0] is not None]
            line += ', ' + ' -> '.join(dict.fromkeys(hashes)) if hashes else ''
            if base and b and b[0] is not None:
                same = source_bytes(base, name) == b[0]
                source_bad += not same
                line += f', gelijk aan bron: {"ja" if same else "nee"}'
        lines.append(line)
    if base:
        for name in sorted(source_code_names(base) - new.keys()):
            source_bad += 1
            lines.append(f'{name}: wel in de bron, niet in de nieuwe bundel')
    lines.append('totaal: ' + ', '.join(f'{v} {k}' for k, v in count.items())
                 + f'; rechten of eigenaar anders: {rights}' + (f'; niet gelijk aan bron: {source_bad}' if base else ''))
    differs = bool(count['anders'] or count['nieuw'] or count['weg'] or rights or source_bad)
    return lines, differs


class Parser(argparse.ArgumentParser):
    def exit(self, status=0, message=None):  # only --help gets here: it compared nothing, so never 0
        sys.exit(2)

    def error(self, message):  # the default text repeats the arguments
        raise Fout('gebruik: vergelijk-bundel.py <oude-commit> <nieuwe-commit> <1|2|3|4|test|test-kind> [--bron <map>]')


def main(argv):
    ap = Parser(allow_abbrev=False, description='Vergelijk een gezinschat-bundel tussen twee commits, in het geheugen.',
                epilog='Let op: uitvoer met hashes hoort niet in de openbare repo of in een pull request. '
                       'Exitcode 0 gelijk, 1 verschil, 2 fout of deze hulp.')
    ap.add_argument('oud')
    ap.add_argument('nieuw')
    ap.add_argument('profiel', choices=PROFILES)
    ap.add_argument('--bron')
    a = ap.parse_args(argv)
    base = None
    if a.bron is not None:
        base = Path(a.bron).resolve()
        need((base / 'plugins').is_dir(), 'de bronmap bestaat niet of heeft geen plugins/')
    check_place()
    old, old_head = load(a.oud, a.profiel, 'oude')
    new, new_head = load(a.nieuw, a.profiel, 'nieuwe')
    lines, differs = compare(old, new, base)
    if old_head != new_head:
        lines.append('metadata of type van het Secret: anders')
        differs = True
    print('\n'.join(lines))
    print(f'profiel-{a.profiel}: {"VERSCHIL" if differs else "GELIJK"}')
    return 1 if differs else 0


if __name__ == '__main__':
    try:
        code = main(sys.argv[1:])
    except Fout as e:
        print(f'vergelijk-bundel: FOUT: {e}', file=sys.stderr)
        code = 2
    except KeyboardInterrupt:
        print('vergelijk-bundel: FOUT: afgebroken', file=sys.stderr)
        code = 2
    except Exception as e:  # a traceback could quote content: only the kind of error
        print(f'vergelijk-bundel: FOUT: onverwacht ({type(e).__name__})', file=sys.stderr)
        code = 2
    sys.exit(code)
