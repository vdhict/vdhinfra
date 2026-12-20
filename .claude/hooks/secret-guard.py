#!/usr/bin/env python3
"""secret-guard.py: keeps secret values out of agent tool output (wq-265, tsk-2026-12-03-901).

Why: inc-2026-12-02-002 (an env grep printed CLOUD_API_KEY) and inc-2026-12-03-001 (a broad UniFi settings read printed
x_mgmt_key). A value that reaches tool output sits in the transcript; a rule in a brief did not stop either. Two halves:

  PreToolUse on Bash   refuses commands that print secrets: env/printenv/set/export -p dumps, echo of a secret-named
                       variable, `kubectl get secret -o yaml|json` (or a jsonpath/template that reads .data),
                       `kubectl exec ... -- env`, cat/head/grep of known secret files, `sops -d`/`age -d`/`op read` to
                       stdout, `talosctl get machineconfig -o yaml`, broad UniFi settings/wlan/network reads, curl -v
                       with an auth header, `gh auth token`, `kubectl config view --raw`.
                       ALLOWED when the output cannot be read: piped into a hash or count (`| sha256sum`,
                       `| shasum -a 256 | cut -c1-8`, `| wc -c`, `| grep -c`), names only (`| cut -d= -f1`), jq that
                       prints keys/length/paths or redacts, any other consuming command (`| kubectl apply -f -`,
                       `| gh auth login --with-token`), `> /dev/null`, or captured into a variable (`T=$(op read ...)`).
                       Writing the value to a file is refused unless the file is in the session scratchpad
                       (/private/tmp/claude-<uid>/) or $TMPDIR: repo files end up in evidence and commits, and /tmp is
                       world-readable. Argus review 2026-12-05 (C1-C5, C7) folded in.
  PostToolUse on Bash  scans the output for secret shapes (gitleaks-style). A hit cannot be un-shown; the hook tells
                       the model not to repeat it and to log an incident, shows the user a one-line alert, and appends
                       {ts, event, tool, rules, hmac8 of each match, hmac8 of the command} to a local log. Never a
                       value, never a plain hash: hmac8 = HMAC-SHA256 under a per-host key (Argus C4), because
                       incidents are public and a plain hash of a short password is a dictionary oracle.

Log: $SECRET_GUARD_LOG or ~/.local/state/claude-secret-guard/hits.jsonl (0600); HMAC key: $SECRET_GUARD_KEY or
~/.local/state/claude-secret-guard/key (0600, made on first use). Both outside the repo.
Fail open: an unreadable event or an internal error gives no output and exit 0 (the other half still runs).
Python 3.9 compatible (/usr/bin/python3 on macOS). Tests: test-secret-guard.sh next to this file.
"""
import datetime
import hashlib
import hmac
import json
import math
import os
import re
import sys

# --------------------------------------------------------------------------------------------------------------------
# deny reasons (what to do instead)

SAFE = ("Safe forms: hash it (`... | shasum -a 256 | cut -c1-8`), count it (`| wc -c`, `| grep -c NAME`), "
        "list names only (`| cut -d= -f1`, `| jq 'keys'`), or capture it (`X=$(...)`) and use it without printing.")
R = {
    'env-dump': "prints the whole environment, which holds API keys and tokens (inc-2026-12-02-002). "
                "Use `printenv NAME` for one non-secret variable, or `env | cut -d= -f1` for the names.",
    'secret-var': "prints a secret-named variable. Check it with `printf %s \"$VAR\" | shasum -a 256 | cut -c1-8` "
                  "or `echo ${#VAR}` (length).",
    'k8s-secret': "prints Secret data. Use `kubectl get secret NAME -o jsonpath='{.data}' | jq 'keys'` for the keys, "
                  "`kubectl describe secret NAME` for sizes, or `-o jsonpath='{.data.KEY}' | base64 -d | shasum -a 256 "
                  "| cut -c1-8` to compare a value.",
    'kubeconfig': "prints client keys. Use `kubectl config view` (redacted) or `kubectl config get-contexts`.",
    'secret-file': "reads a secret file (key, token, passphrase, kubeconfig, .env, environ). Use `test -s FILE`, "
                   "`wc -c FILE` or `shasum -a 256 FILE | cut -c1-8`.",
    'decrypt': "decrypts to stdout, to a shared or repo file, or into an editor. Decrypted files go to the session "
               "scratchpad (/private/tmp/claude-<uid>/...) or $TMPDIR only, never /tmp or the repo. Use `sops -d FILE | yq 'keys'`, `sops -d FILE | kubectl apply -f -`, "
               "`sops exec-env FILE 'cmd'`, or hash a field.",
    'op': "reveals a 1Password value. Capture it (`X=$(op read ...)`) and use it, or hash it; `op item get` without "
          "--reveal shows the fields.",
    'keychain': "prints a keychain password. Capture or hash it.",
    'gh-token': "prints a forge/GitHub token. Use `gh auth status` without -t, or hash it.",
    'talos-config': "prints Talos machine config / secrets (CA keys, tokens). Use `talosctl get mc -o jsonpath=...` on "
                    "a non-secret field piped to a hash, or `talosctl get machineconfig` (table).",
    'unifi-broad': "is a broad UniFi read of an object that holds x_ secrets (x_mgmt_key, x_passphrase, "
                   "x_inform_authkey; inc-2026-12-03-001). Pipe it into jq with an explicit projection of non-secret "
                   "fields, e.g. `| jq '.data[] | {key, name}'`, or `| jq 'keys'` / a redact walk.",
    'curl-verbose-auth': "curl -v/--trace prints the request headers, including the auth header. Drop -v or use "
                         "`-w '%{http_code}\\n' -o /dev/null`.",
}


def reason(rule):
    return "secret-guard (wq-265): this command %s %s" % (R[rule], SAFE)


# --------------------------------------------------------------------------------------------------------------------
# shell lexing (approximate; quoted text is one word, heredoc bodies are data)

OPS = ['&&', '||', '$(', '<(', '>(', '>>', '&>', '|&', '|', ';', '&', '(', ')', '`', '\n', '<', '>']


def strip_heredocs(command):
    clean, pending = [], []
    for line in command.splitlines():
        if pending:
            tabs, delimiter = pending[0]
            if (line.lstrip('\t') if tabs else line) == delimiter:
                pending.pop(0)
            continue
        clean.append(line)
        for m in re.finditer(r"<<(-)?\s*['\"]?(\w+)['\"]?", line):
            pending.append((bool(m[1]), m[2]))
    out = '\n'.join(clean)
    return re.sub(r"<<-?\s*['\"]?\w+['\"]?", ' ', out)


def lex(s):
    toks, cur, inword, i, n = [], [], False, 0, len(s)

    def flush():
        if inword:
            toks.append(('w', ''.join(cur)))
        del cur[:]

    while i < n:
        c = s[i]
        if c in ' \t\r':
            flush(); inword = False; i += 1; continue
        if c == '\\' and i + 1 < n:
            if s[i + 1] != '\n':
                cur.append(s[i + 1]); inword = True
            i += 2; continue
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise ValueError('quote')
            cur.append(s[i + 1:j]); inword = True; i = j + 1; continue
        if c == '"':
            j, buf = i + 1, []
            while j < n and s[j] != '"':
                if s[j] == '\\' and j + 1 < n and s[j + 1] in '"\\$`\n':
                    buf.append(s[j + 1]); j += 2; continue
                buf.append(s[j]); j += 1
            if j >= n:
                raise ValueError('quote')
            cur.append(''.join(buf)); inword = True; i = j + 1; continue
        if s.startswith('${', i):
            j = s.find('}', i)
            if j < 0:
                raise ValueError('brace')
            cur.append(s[i:j + 1]); inword = True; i = j + 1; continue
        if s.startswith('$((', i):
            j = s.find('))', i)
            j = n - 2 if j < 0 else j
            cur.append(s[i:j + 2]); inword = True; i = j + 2; continue
        if c == '#' and not inword:
            j = s.find('\n', i)
            i = n if j < 0 else j
            continue
        op = next((o for o in OPS if s.startswith(o, i)), None)
        if op:
            if op in ('>', '>>', '<') and inword and ''.join(cur).isdigit():
                del cur[:]; inword = False      # fd number, e.g. 2>
            if op in ('>', '>>') and s.startswith('&', i + len(op)):
                j = i + len(op) + 1             # fd dup like 2>&1: no file
                while j < n and (s[j].isdigit() or s[j] == '-'):
                    j += 1
                flush(); inword = False; i = j; continue
            flush(); inword = False
            toks.append(('op', op)); i += len(op); continue
        cur.append(c); inword = True; i += 1
    flush()
    return toks


class Cmd(object):
    def __init__(self):
        self.args, self.redirs = [], []


class Pipe(object):
    def __init__(self, captured):
        self.cmds, self.captured = [], captured


ASSIGN = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
DECL = ('export', 'local', 'declare', 'readonly', 'typeset')


def parse(toks):
    pipes, stack = [], []
    pipe, cmd, want = Pipe(False), Cmd(), None

    def end_cmd():
        if cmd.args or cmd.redirs:
            pipe.cmds.append(cmd)

    def end_pipe():
        end_cmd()
        if pipe.cmds:
            pipes.append(pipe)

    for kind, val in toks:
        if want:
            if kind == 'w':
                cmd.redirs.append((want, val)); want = None; continue
            want = None
        if kind == 'w':
            if val in ('{', '}'):
                end_pipe(); pipe, cmd = Pipe(pipe.captured), Cmd(); continue
            cmd.args.append(val); continue
        if val in ('>', '>>', '&>', '<'):
            want = val; continue
        if val in ('|', '|&'):
            end_cmd(); cmd = Cmd(); continue
        if val in (';', '&&', '||', '&', '\n'):
            end_pipe(); pipe, cmd = Pipe(pipe.captured), Cmd(); continue
        if val == '`' and stack and stack[-1][2] == '`':
            val = ')'
        if val in ('$(', '`', '<(', '>(', '('):
            captured = False
            if val in ('$(', '`'):
                a = cmd.args
                captured = bool(a) and bool(ASSIGN.match(a[-1])) and a[-1].endswith('=') and \
                    all(ASSIGN.match(x) or x in DECL for x in a)
            elif val == '<(':
                captured = True                 # read by the parent command as a file, e.g. --key-file=<(...)
            elif val == '(':
                captured = pipe.captured
            if val != '(':
                cmd.args.append('__SUBST__')
            stack.append((pipe, cmd, '`' if val == '`' else ')'))
            pipe, cmd = Pipe(captured), Cmd(); continue
        if val == ')':
            end_pipe()
            if stack:
                pipe, cmd, _ = stack.pop()
            else:
                pipe, cmd = Pipe(False), Cmd()
            continue
    end_pipe()
    while stack:
        p, c, _ = stack.pop()
        if c.args or c.redirs:
            p.cmds.append(c)
        if p.cmds and p not in pipes:
            pipes.append(p)
    return pipes


# --------------------------------------------------------------------------------------------------------------------
# classification

WRAPPERS = {'sudo', 'command', 'exec', 'time', 'nice', 'nohup', 'builtin', 'then', 'do', 'else', 'elif', 'if',
            '!', 'until', 'caffeinate'}


def strip_wrappers(args):
    a = list(args)
    while a:
        t = a[0]
        if ASSIGN.match(t) and t not in DECL:
            a.pop(0); continue
        if t in WRAPPERS:
            a.pop(0)
            while a and a[0].startswith('-'):
                a.pop(0)
            continue
        if t in ('timeout', 'gtimeout'):
            a.pop(0)
            while a and a[0].startswith('-'):
                a.pop(0)
            if a:
                a.pop(0)
            continue
        if t == 'mise' and len(a) > 1 and a[1] in ('exec', 'x') and '--' in a:
            a = a[a.index('--') + 1:]; continue
        break
    return a


SECRET_SEGS = {'KEY', 'APIKEY', 'TOKEN', 'SECRET', 'PASSWORD', 'PASSWD', 'PASS', 'PASSPHRASE', 'PW', 'PSK',
               'CREDENTIAL', 'CREDENTIALS', 'CREDS', 'PRIVATE', 'BEARER', 'COOKIE', 'AUTHKEY'}


def secret_name(name):
    up = name.upper()
    if up in ('PWD', 'OLDPWD'):
        return False
    loose = {'PASS', 'PW'} if not name.isupper() else set()   # $pass/$pw are test counters; $PASS is a passphrase
    return any((s in SECRET_SEGS and s not in loose) or s.endswith(('TOKEN', 'SECRET', 'APIKEY', 'PASSWORD'))
               for s in up.split('_'))


def secret_var_ref(word):
    for m in re.finditer(r'\$(\{)?(#)?([A-Za-z_][A-Za-z0-9_]*)', word):
        if m.group(2):
            continue
        if secret_name(m.group(3)):
            return True
    return False


SECRET_PATHS = [re.compile(p, re.I) for p in (
    r'(^|/)age\.key$', r'sops/age/keys\.txt$', r'(^|/)[^/]*luks[-_]?passphrase[^/]*$', r'(^|/)passphrase(\.txt)?$',
    r'\.config/(.+/)?[^/]*(token|secret|credential|api[-_]?key|password|hmac-key)[^/]*$',
    r'(^|/)\.netrc$', r'(^|/)\.git-credentials$', r'(^|/)\.docker/config\.json$', r'(^|/)\.ssh/id_[^/.]+$',
    r'(^|/)\.pgpass$', r'(^|/)\.aws/credentials$', r'(^|/)(var/)?run/secrets/', r'/proc/[^/]+/environ$',
    r'(^|/)\.env(\.(?!example$|sample$|template$)[\w-]+)?$', r'(^|/)(kubeconfig|talosconfig)$', r'\.kube/config$',
    r'\.talos/config$', r'(^|/)[^/]*\.(key|p12|pfx)$', r'(^|/)[^/]*private[^/]*\.pem$', r'(^|/)hmac-key$',
    r'(^|/)([^/]*[-_.])?token$', r'(^|/)hasskey$', r'(^|/)[^/]*(secret|credential)s?(\.(txt|json|env|key))?$',
)]


GLOB_PROBES = ('token', 'age.key', 'keys.txt', 'credentials', 'id_ed25519', 'id_rsa', 'config.json', 'hmac-key',
               'luks-passphrase', 'environ', '.env', 'secret.json')


def secret_path(word):
    if word.endswith(('.pub', '.sops.yaml', '.sops.yml', '.sha256')):
        return False
    if any(p.search(word) for p in SECRET_PATHS):
        return True
    if re.search(r'[*?]', word):                    # a glob that can expand to a secret file
        import fnmatch
        d, _, base = word.rpartition('/')
        return any(fnmatch.fnmatch(c, base) and any(p.search((d + '/' if d else '') + c) for p in SECRET_PATHS)
                   for c in GLOB_PROBES)
    return False


GREP_VAL = {'-e', '--regexp', '-f', '--file', '-A', '-B', '-C', '-m', '--max-count', '--include', '--exclude',
            '--exclude-dir', '-g', '--glob', '-t', '--type', '-T', '--type-add', '-d', '-D', '--context',
            '--after-context', '--before-context', '--label', '--color', '--colour'}


def grep_files(rest):
    """File operands of grep/rg: the first positional is the PATTERN unless -e/-f gave it (Argus C1)."""
    pos, given, i = [], False, 0
    while i < len(rest):
        t = rest[i]
        if t == '--':
            pos.extend(rest[i + 1:]); break
        if t in GREP_VAL:
            given = given or t in ('-e', '--regexp', '-f', '--file')
            i += 2; continue
        if t.startswith(('--regexp=', '--file=')) or re.match(r'^-[A-Za-z]*e.+', t):
            given = True
        if not t.startswith('-'):
            pos.append(t)
        i += 1
    return pos if given else pos[1:]


READERS = {'cat', 'bat', 'batcat', 'less', 'more', 'head', 'tail', 'tac', 'nl', 'xxd', 'od', 'hexdump', 'strings',
           'base64', 'grep', 'egrep', 'fgrep', 'rg', 'awk', 'gawk', 'sed', 'jq', 'yq', 'sort', 'uniq', 'cut',
           'column', 'fold', 'paste', 'view', 'vi', 'vim', 'nano', 'pr', 'expand', 'iconv', 'dd'}
PASS = READERS | {'tee', 'tr', 'xargs', 'python', 'python3', 'perl', 'ruby', 'node', 'sh', 'bash', 'zsh',
                  'while', 'rev', 'fmt', 'envsubst', 'cat', 'json_pp', 'jless', 'fx', 'gron'}
QUIET_GREP = re.compile(r'^-(-count|-quiet|-silent|-files-with(out)?-match(es)?|[a-zA-Z]*[cqlL][a-zA-Z]*)$')
# strict (k8s Secret, decrypt): the LAST top-level stage must be one of these and the program has no top-level comma
JQ_STRICT_LAST = re.compile(r'^(keys|keys_unsorted|keys\[\]|keys_unsorted\[\]|length|map_values\(\s*length\s*\)|'
                            r'paths|\[\s*paths\s*\]|type)$')
JQ_SECRET_WORD = re.compile(r'x_|pass|secret|token|psk|_key\b|apikey|authkey|config_network', re.I)
JQ_BARE_DOT = re.compile(r'(^|[,:(|\[]|\bthen\b|\belse\b)\s*\.\s*($|[,})\]|]|\bend\b)')


def jq_program(rest):
    skip_val = {'--arg', '--argjson', '--slurpfile', '--rawfile', '-f', '--from-file', '--indent', '--args'}
    i = 0
    while i < len(rest):
        t = rest[i]
        if t in skip_val:
            i += 3 if t in ('--arg', '--argjson', '--slurpfile', '--rawfile') else 2; continue
        if t.startswith('-') and t != '-':
            i += 1; continue
        return t
    return ''


def jq_split(prog, sep):
    """Split a jq program on sep at depth 0 (outside (), [], {} and strings)."""
    parts, depth, cur, instr, i = [], 0, [], False, 0
    while i < len(prog):
        c = prog[i]
        if instr:
            cur.append(c)
            if c == '\\' and i + 1 < len(prog):
                cur.append(prog[i + 1]); i += 2; continue
            if c == '"':
                instr = False
        elif c == '"':
            instr = True; cur.append(c)
        elif c in '([{':
            depth += 1; cur.append(c)
        elif c in ')]}':
            depth -= 1; cur.append(c)
        elif c == sep and depth == 0 and not (sep == '|' and prog[i + 1:i + 2] == '='):
            parts.append(''.join(cur).strip()); cur = []
        else:
            cur.append(c)
        i += 1
    parts.append(''.join(cur).strip())
    return parts


def jq_strict_sink(prog):
    """k8s Secret / decrypted data: only names, counts or types may come out (Argus C5)."""
    if not prog or len(jq_split(prog, ',')) > 1:
        return False
    return bool(JQ_STRICT_LAST.match(jq_split(prog, '|')[-1]))


FIELD_PATH = re.compile(r'^(\.[A-Za-z_][A-Za-z0-9_]*(\[\d*\])?)*\.[A-Za-z_][A-Za-z0-9_]*$')


def jq_stage_narrow(stage):
    stage = stage.strip()
    if JQ_STRICT_LAST.match(stage):
        return True
    if re.match(r'^\{.*\}$', stage, re.S):
        return True
    if re.match(r'^\[.*\]$', stage, re.S):
        return jq_narrow(stage[1:-1])
    if re.match(r'^"(?:[^"\\]|\\.)*"$', stage) and '\\(' in stage:
        return True
    items = jq_split(stage, ',')
    return all(FIELD_PATH.match(x) for x in items)


def jq_narrow(prog):
    """True when a jq/yq program only projects named non-secret fields (UniFi read-backs; Argus C2)."""
    if not prog or JQ_SECRET_WORD.search(prog) or JQ_BARE_DOT.search(prog):
        return False
    if jq_strict_sink(prog):
        return True
    stages = jq_split(prog, '|')
    while len(stages) > 1 and re.match(r'^@(tsv|csv|text|sh)$', stages[-1]):
        stages.pop()
    last = stages[-1]
    if len(jq_split(last, ',')) > 1 and not all(FIELD_PATH.match(x) for x in jq_split(last, ',')):
        return False
    return jq_stage_narrow(last)


def names_only(name, rest):
    j = ' '.join(rest)
    if name == 'cut':
        return bool(re.search(r"-d\s*=|--delimiter=?\s*=", j)) and bool(re.search(r'-f\s*1\b|--fields=?\s*1\b', j))
    if name in ('awk', 'gawk'):
        return bool(re.search(r'-F\s*=', j)) and bool(re.search(r'\{\s*print \$1\s*\}', j))
    if name == 'sed':
        return bool(re.search(r's([/|#])=\.\*\1\1', j))
    return False


def classify(cmd, strict=True):
    """'sink' when the command does not show what it reads on stdin, 'pass' when it may print it."""
    a = strip_wrappers(cmd.args)
    if not a:
        return 'sink'
    name, rest = os.path.basename(a[0]), a[1:]
    if name in ('grep', 'egrep', 'fgrep', 'rg') and any(QUIET_GREP.match(t) for t in rest):
        return 'sink'
    if names_only(name, rest):
        return 'sink'
    if name in ('jq', 'yq'):
        prog = jq_program(rest)
        if jq_strict_sink(prog) if strict else jq_narrow(prog):
            return 'sink'
        return 'pass'
    if name in ('head',) and any(t in ('-c0', '-n0') for t in rest):
        return 'sink'
    if name == 'xargs':
        return 'pass'
    return 'pass' if name in PASS else 'sink'


# Argus C3: only per-user temp dirs (the session scratchpad, $TMPDIR); /tmp is world-readable (umask 022)
TEMP_TARGET = re.compile(r'^(/private/tmp/claude-[0-9]+/|/private/var/folders/|/var/folders/|\$\{?TMPDIR\b)')


def safe_target(target):
    return target == '/dev/null' or bool(TEMP_TARGET.match(target))


def out_redirect(cmd):
    """None: stdout not redirected; 'null': to /dev/null or a per-user temp dir (not repo, evidence or /tmp); 'file'."""
    res = None
    for op, target in cmd.redirs:
        if op in ('>', '>>', '&>'):
            res = 'null' if safe_target(target) else 'file'
    a = strip_wrappers(cmd.args)
    if a and os.path.basename(a[0]) in ('curl', 'wget'):
        for i, t in enumerate(a[1:], 1):
            v = None
            if t in ('-o', '--output', '-O', '--output-document') and i + 1 < len(a):
                v = a[i + 1]
            elif t.startswith('--output=') or t.startswith('--output-document='):
                v = t.split('=', 1)[1]
            if v is not None and v != '-':
                res = 'null' if safe_target(v) else 'file'
    return res


# --------------------------------------------------------------------------------------------------------------------
# rules for one simple command

KUBE_VAL = {'-n', '--namespace', '--context', '--kubeconfig', '-l', '--selector', '-o', '--output', '--template',
            '-c', '--container', '--field-selector', '-f', '--filename', '--cluster', '--user', '-s', '--server',
            '--as', '--sort-by', '--request-timeout', '--token', '-L', '--label-columns', '--chunk-size'}
SECRET_RES = re.compile(r'(?i)(^|,)secrets?(\.v1\.?)?(,|/|$)')
DATA_RE = re.compile(r'(?i)(?<![a-z])data\b|stringdata|\{\s*@\s*\}|\{\s*\.\s*\}|\.\.|\{\{\s*\.\s*\}\}|\{\{\s*json\s*\.\s*\}\}|'
                     r'\{\{\s*toYaml\s*\.\s*\}\}|\{\.items\[\*\]\}|\{\.items\}')


def split_flags(rest, valflags):
    pos, out, tmpl = [], None, None
    i = 0
    while i < len(rest):
        t = rest[i]
        if t == '--':
            break
        if t in valflags:
            v = rest[i + 1] if i + 1 < len(rest) else ''
            if t in ('-o', '--output'):
                out = v
            if t == '--template':
                tmpl = v
            i += 2; continue
        if t.startswith('--output='):
            out = t.split('=', 1)[1]
        elif t.startswith('--template='):
            tmpl = t.split('=', 1)[1]
        elif t.startswith('-o') and not t.startswith('--') and len(t) > 2:
            out = t[2:].lstrip('=')
        elif not t.startswith('-'):
            pos.append(t)
        i += 1
    return pos, out, tmpl


def output_leaks(out, tmpl):
    if not out:
        return False
    fmt, _, expr = out.partition('=')
    fmt = fmt.lower()
    if fmt in ('yaml', 'json'):
        return True
    if fmt.endswith('-file'):
        return True
    if fmt in ('jsonpath', 'jsonpath-as-json', 'go-template', 'template', 'custom-columns'):
        expr = expr or tmpl or ''
        return not expr or bool(DATA_RE.search(expr))
    return False


def kubectl_rule(rest, depth):
    pos, out, tmpl = split_flags(rest, KUBE_VAL)
    if not pos:
        return None
    sub = pos[0]
    if sub in ('exec', 'debug') and '--' in rest:
        return hit(rest[rest.index('--') + 1:], depth + 1)
    if sub in ('view-secret', 'view_secret'):
        return 'k8s-secret'
    if sub == 'get' and any(SECRET_RES.search(r) for r in pos[1:]) and output_leaks(out, tmpl):
        return 'k8s-secret'
    if sub == 'create' and pos[1:2] == ['secret'] and output_leaks(out, tmpl):
        return 'k8s-secret'
    if sub == 'config' and 'view' in pos and '--raw' in rest:
        return 'kubeconfig'
    if sub == 'get' and any(re.search(r'(?i)/secrets(/|$)', t) for t in rest):     # kubectl get --raw .../secrets/x
        return 'k8s-secret'
    if sub == 'edit' and any(SECRET_RES.search(r) for r in pos[1:]):
        return 'k8s-secret'
    return None


TALOS_VAL = {'-n', '--nodes', '-e', '--endpoints', '--talosconfig', '-o', '--output', '--context', '--namespace'}


def talos_rule(rest):
    pos, out, tmpl = split_flags(rest, TALOS_VAL)
    if not pos:
        return None
    if pos[0] == 'get' and len(pos) > 1:
        r = pos[1].lower()
        mc = r in ('mc', 'mcs', 'machineconfig', 'machineconfigs')
        if (mc or 'secret' in r or 'certificate' in r) and \
                (output_leaks(out, tmpl) or (mc and out and out.split('=')[0] not in ('table', 'name'))):
            return 'talos-config'
    if pos[0] == 'read' and any(re.search(r'(?i)config|secret|/system/state', p) for p in pos[1:]):
        return 'talos-config'
    return None


def op_rule(rest):
    pos = [t for t in rest if not t.startswith('-')]
    has_out = any(t in ('-o', '--out-file') or t.startswith(('--out-file=', '-o=')) for t in rest)
    if pos[:1] == ['read'] and not has_out:
        return 'op'
    if pos[:2] == ['item', 'get'] and '--reveal' in rest:
        return 'op'
    if pos[:1] == ['inject'] and not has_out:
        return 'op'
    if pos[:2] == ['document', 'get'] and not has_out:
        return 'op'
    if pos[:1] == ['run'] and '--no-masking' in rest:
        return 'op'
    return None


UNIFI_BROAD = re.compile(r'/(rest|get|list)/(setting|wlanconf|networkconf|radiusprofile|account|dynamicdns|hotspotop)'
                         r'\b|/stat/device\b(?!-)|/v2/api/site/[^/\s]+/(wlan|radius|wan|vpn|setting)', re.I)
AUTH_HDR = re.compile(r'(?i)^\s*(authorization|x-api-key|cookie|x-auth-token|private-token|x-csrf-token)\s*:')


def curl_rule(name, rest):
    if name in ('curl', 'wget', 'http', 'https', 'xh') and any(UNIFI_BROAD.search(t) for t in rest):
        return 'unifi-broad'
    if name == 'curl':
        if any(t.startswith('--trace') for t in rest):
            return 'curl-verbose-auth'
        verbose = any(t in ('-v', '--verbose') or
                      (re.match(r'^-[a-zA-Z]*v[a-zA-Z]*$', t) and not t.startswith('--')) for t in rest)
        auth = any(AUTH_HDR.match(t) or t.startswith('@') for t in rest) or \
            any(t in ('-u', '--user', '--oauth2-bearer') for t in rest)
        if verbose and auth:
            return 'curl-verbose-auth'
    return None


def flag_value(rest, flags):
    for i, t in enumerate(rest):
        if t in flags and i + 1 < len(rest):
            return rest[i + 1]
        for f in flags:
            if f.startswith('--') and t.startswith(f + '='):
                return t.split('=', 1)[1]
    return None


SHELLS = ('sh', 'bash', 'zsh', 'dash', 'ksh')
SSH_VAL = set('bcDEeFIiJLlmOoPpQRSWw')


# C8 (tsk-2026-12-19-138): `python3 -c`, `node -e`, `ruby -e`, `perl -e` ... printing the whole environment or a
# secret-named variable. Names only (os.environ.keys(), Object.keys(process.env)) and non-secret reads stay open.
ENV_WHOLE = re.compile(r'(os\.environ(?![\[\w.])|os\.environ\.(items|copy)\b|dict\(\s*os\.environ|process\.env(?![\[\w.])'
                       r'|Object\.(entries|values|assign)\(\s*process\.env|\bENV\.(to_h|to_a|each|inspect|map)\b|\bp+\s+ENV\b|%ENV\b(?!\s*\{)'
                       r'|\$_ENV\b(?!\s*\[)|\bgetenv\(\s*\))')
ENV_NAMED = re.compile(r"(?:environ|process\.env|ENV|getenv|\$_ENV|\$ENV)\s*[\[.(]?\s*\{?\s*[\"']([A-Za-z0-9_]+)[\"']")


ENV_DOT = re.compile(r'process\.env\.([A-Za-z0-9_]+)')


def inline_env_leak(rest):
    code = ' '.join(t for t in rest if not t.startswith('-') or len(t) > 3 or t in ('-c', '-e', '-pe', '-ne', '-r'))
    if ENV_WHOLE.search(code):
        return True
    return any(secret_name(m.group(1)) for rx in (ENV_NAMED, ENV_DOT) for m in rx.finditer(code))



def hit(args, depth=0):
    """Rule id when this simple command, run on its own, prints a secret; else None."""
    if depth > 5:
        return None
    a = strip_wrappers(args)
    if not a:
        return None
    name, rest = os.path.basename(a[0]), a[1:]
    if name == 'env':
        j = 0
        while j < len(rest):
            t = rest[j]
            if t in ('-u', '--unset', '-C', '--chdir', '-S', '--split-string', '-P'):
                j += 2
            elif t.startswith('-') or ASSIGN.match(t):
                j += 1
            else:
                break
        return 'env-dump' if j >= len(rest) else hit(rest[j:], depth + 1)
    if name == 'printenv':
        names = [t for t in rest if not t.startswith('-')]
        if not names:
            return 'env-dump'
        return 'secret-var' if any(secret_name(n) for n in names) else None
    if name == 'set' and not rest:
        return 'env-dump'
    if name == 'export' and all(t == '-p' for t in rest):
        return 'env-dump'
    if name in ('declare', 'typeset'):
        flags = ''.join(t.lstrip('-') for t in rest if t.startswith('-'))
        names = [t for t in rest if not t.startswith('-')]
        if not names and set(flags) <= set('pxgraAil'):
            return 'env-dump'
        if 'p' in flags and any(secret_name(n) for n in names):
            return 'secret-var'
        return None
    if name in ('echo', 'printf', 'print'):
        return 'secret-var' if any(secret_var_ref(t) for t in rest) else None
    if name in SHELLS:
        for i, t in enumerate(rest):
            if re.match(r'^-[a-zA-Z]*c[a-zA-Z]*$', t) and i + 1 < len(rest):
                return analyze(rest[i + 1], depth + 1)
        return None
    if name == 'ssh':
        i = 0
        while i < len(rest) and rest[i].startswith('-'):
            i += 2 if (len(rest[i]) == 2 and rest[i][1] in SSH_VAL) else 1
        if i + 1 < len(rest):
            return analyze(' '.join(rest[i + 1:]), depth + 1)
        return None
    if name in ('kubectl', 'kubecolor'):
        return kubectl_rule(rest, depth)
    if name == 'talosctl':
        return talos_rule(rest)
    if name in READERS:
        if name in ('grep', 'egrep', 'fgrep', 'rg'):
            if any(QUIET_GREP.match(t) for t in rest):
                return None
            return 'secret-file' if any(secret_path(t) for t in grep_files(rest)) else None
        if any(secret_path(t) for t in rest if not t.startswith('-') or name == 'dd'):
            return 'secret-file'
        if name == 'dd' and any(t.startswith('if=') and secret_path(t[3:]) for t in rest):
            return 'secret-file'
        return None
    if name == 'sops':
        dec = any(t in ('-d', '--decrypt', 'decrypt') for t in rest)
        pos = [t for t in rest if not t.startswith('-')]
        if 'edit' in pos[:1] or (not dec and len(pos) == 1 and len(rest) == 1):     # editor: plaintext in a buffer
            return 'decrypt'
        if dec and not safe_target(flag_value(rest, ('--output',)) or '-'):
            return 'decrypt'
        return None
    if name == 'age':
        dec = any(t in ('-d', '--decrypt') for t in rest)
        if dec and not safe_target(flag_value(rest, ('-o', '--output')) or '-'):
            return 'decrypt'
        return None
    if name in ('cp', 'install', 'ditto') and rest and rest[-1] in ('/dev/stdout', '/dev/stderr', '/dev/tty', '-') \
            and any(secret_path(t) for t in rest[:-1]):
        return 'secret-file'
    if name == 'xargs':
        i = 0
        while i < len(rest) and rest[i].startswith('-'):
            i += 2 if rest[i] in ('-n', '-L', '-P', '-I', '-s', '-d', '-E') else 1
        return hit(rest[i:], depth + 1) if i < len(rest) else None
    if re.match(r'^(python[0-9.]*|node|nodejs|deno|bun|ruby|perl|php)$', name) and inline_env_leak(rest):
        return 'env-dump'                           # C8: inline interpreter code that prints the environment
    if name == 'ps' and any(not t.startswith('-') and 'e' in t for t in rest):
        return 'env-dump'                           # BSD ps e / eww shows each process environment
    if name == 'launchctl' and rest[:1] == ['getenv'] and any(secret_name(t) for t in rest[1:]):
        return 'secret-var'
    if name == 'git' and 'config' in rest[:3] and \
            any(re.search(r'(?i)extraheader|password|token|credential', t) for t in rest):
        return 'gh-token'
    if name == 'age-keygen':
        if '-y' not in rest and not any(t in ('-o', '--output') for t in rest):
            return 'decrypt'
        return None
    if name == 'op':
        return op_rule(rest)
    if name == 'security' and rest[:1] and rest[0] in ('find-generic-password', 'find-internet-password'):
        return 'keychain' if ('-w' in rest or '-g' in rest) else None
    if name in ('gh', 'tea', 'glab'):
        if rest[:2] == ['auth', 'token'] or (rest[:2] == ['auth', 'status'] and ('-t' in rest or '--show-token' in rest)):
            return 'gh-token'
        return None
    if name == 'git' and 'credential' in rest and 'fill' in rest:
        return 'gh-token'
    return curl_rule(name, rest)


def cmd_hit(cmd, depth):
    h = hit(cmd.args, depth)
    if h:
        return h
    if any(op == '<' and secret_path(t) for op, t in cmd.redirs) and classify(cmd) == 'pass':
        return 'secret-file'
    return None


def fed_secret_names(pipe, i):
    """xargs kubectl get -o yaml|json fed by an earlier stage that lists Secrets."""
    a = strip_wrappers(pipe.cmds[i].args)
    if not a or os.path.basename(a[0]) != 'xargs' or 'kubectl' not in a:
        return False
    inner = a[a.index('kubectl') + 1:]
    pos, out, tmpl = split_flags(inner, KUBE_VAL)
    if pos[:1] != ['get'] or not output_leaks(out, tmpl):
        return False
    return any(any(SECRET_RES.search(t) for t in c.args) for c in pipe.cmds[:i])


def pipeline_verdict(pipe, depth):
    for i, cmd in enumerate(pipe.cmds):
        rule = cmd_hit(cmd, depth) or ('k8s-secret' if fed_secret_names(pipe, i) else None)
        if not rule:
            continue
        if rule == 'curl-verbose-auth':
            return rule                             # -v/--trace write the headers to stderr: no pipe or -o hides them
        r = out_redirect(cmd)
        if r == 'null':
            continue
        if r == 'file':
            return rule
        strict = rule != 'unifi-broad'
        ok = False
        for later in pipe.cmds[i + 1:]:
            if classify(later, strict) == 'sink' or out_redirect(later) == 'null':
                ok = True
                break
            if out_redirect(later) == 'file':
                break
        else:
            ok = ok or pipe.captured
        if not ok:
            return rule
    return None


def analyze(command, depth=0):
    """Rule id of the first pipeline that would print a secret, else None. Raises on unparseable input."""
    if depth > 5:
        return None
    vars_ = {}
    for pipe in parse(lex(strip_heredocs(command))):
        for c in pipe.cmds:
            c.args = [expand(t, vars_) for t in c.args]
            c.redirs = [(op, expand(t, vars_)) for op, t in c.redirs]
        v = pipeline_verdict(pipe, depth)
        if v:
            return v
        if len(pipe.cmds) == 1 and pipe.cmds[0].args and all(ASSIGN.match(t) for t in pipe.cmds[0].args):
            for t in pipe.cmds[0].args:
                k, _, val = t.partition('=')
                if '__SUBST__' not in val:
                    vars_[k] = val
    return None


def expand(word, vars_):
    if not vars_ or '$' not in word:
        return word
    return re.sub(r'\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?', lambda m: vars_.get(m.group(1), m.group(0)), word)


# --------------------------------------------------------------------------------------------------------------------
# PostToolUse: output scanning

def entropy(s):
    if not s:
        return 0.0
    counts = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    return -sum(c / len(s) * math.log(c / len(s), 2) for c in counts.values())


PLACEHOLDER = re.compile(r'(?i)redacted|example|changeme|placeholder|x{8,}|\*{4,}|^<|^\$|^\{|^%|^\[|^/|^enc\[|^null$|'
                         r'^true$|^false$|^none$|^sha256:')
PATTERNS = [
    ('anthropic-key', re.compile(r'sk-ant-[a-z0-9]{2,8}-[A-Za-z0-9_\-]{20,}'), 0),
    ('openai-key', re.compile(r'\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}'), 0),
    ('aws-access-key', re.compile(r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b'), 0),
    ('github-token', re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})'), 0),
    ('gitlab-token', re.compile(r'\bglpat-[A-Za-z0-9_\-]{20,}'), 0),
    ('slack-token', re.compile(r'\bxox[abposr]-[A-Za-z0-9\-]{10,}'), 0),
    ('op-service-account', re.compile(r'\bops_[A-Za-z0-9_\-]{50,}'), 0),
    ('age-secret-key', re.compile(r'AGE-SECRET-KEY-1[0-9A-Z]{50,}'), 0),
    ('pem-private-key', re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----\s*\n\s*[A-Za-z0-9+/=:\-, ]{40,}'),
     0),
    ('jwt', re.compile(r'\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}'), 0),
    ('bearer-header', re.compile(r'(?i)(?:authorization:\s*bearer|x-api-key:)\s+([A-Za-z0-9._~+/=\-]{20,})'), 1),
    ('url-credentials', re.compile(r'\b[a-z][a-z0-9+.\-]*://[^/\s:@"\']+:([^/\s@"\']{6,})@(?!sha256:)'), 1),
    ('unifi-x-secret', re.compile(r'(?i)["\']?\bx_[a-z_]*(?:key|password|passphrase|secret|psk)["\']?\s*[:=]\s*'
                                  r'["\']?([^"\'\s,}]{6,})'), 1),
    ('password-field', re.compile(r'(?i)\b(?:password|passwd|passphrase|psk)["\']?\s*[:=]\s*["\']?([^\s"\',}]{8,})'),
     1),
    ('generic-secret', re.compile(r'(?i)\b[A-Za-z0-9_.\-]*?(?:api[_-]?key|access[_-]?key|secret|token|passw(?:or)?d|'
                                  r'passphrase|auth[_-]?key|private[_-]?key|_key|-key)["\']?\s*(?:[:=]|=>)\s*["\']?'
                                  r'([A-Za-z0-9+/=_\-.~]{32,})'), 1),
]
CODE_LIKE = re.compile(r'[()\\|{\[`]')
DOTTED = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+$')
def random_seg(x):
    """A dotted value segment that looks generated (token part), not a code identifier like SEARCH_V7_KEY."""
    return len(x) >= 8 and '_' not in x and bool(re.search(r'[0-9]', x)) and bool(re.search(r'[a-z]', x)) \
        and bool(re.search(r'[A-Z]', x))


PEM_B64 = re.compile(r'LS0tLS1CRUdJTi[A-Za-z0-9+/=]{20,}')


def scan(text):
    """[(rule, match)] for every secret-shaped match in text. Matches never leave this process unhashed."""
    found, seen = [], set()
    for rule, rx, grp in PATTERNS:
        for m in rx.finditer(text):
            val = m.group(grp)
            if not val or val in seen:
                continue
            if grp:
                if PLACEHOLDER.search(val):
                    continue
                if CODE_LIKE.search(val) or (DOTTED.match(val) and not any(random_seg(x) for x in val.split('.'))):
                    continue
                if rule == 'password-field' and not re.search(r'[0-9A-Z]|[^A-Za-z0-9]', val):
                    continue
                if rule == 'generic-secret':
                    if not (re.search(r'[0-9]', val) and re.search(r'[A-Za-z]', val)):
                        continue
                    if re.search(r'(?i)public|pub_|fingerprint|sha\d*|hash|checksum|digest', m.group(0).split(val)[0]):
                        continue
                    if entropy(val) < 3.0:
                        continue
                if rule in ('password-field', 'url-credentials') and entropy(val) < 2.0:
                    continue
            seen.add(val)
            found.append((rule, val))
    for m in PEM_B64.finditer(text):
        try:
            import base64
            head = base64.b64decode(m.group(0)[:80] + '=' * (-len(m.group(0)[:80]) % 4), validate=False)
        except Exception:
            continue
        if b'PRIVATE KEY' in head and m.group(0) not in seen:
            seen.add(m.group(0))
            found.append(('pem-private-key-b64', m.group(0)))
    return found


def strings_in(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            for s in strings_in(v):
                yield s
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            for s in strings_in(v):
                yield s


STATE_DIR = '~/.local/state/claude-secret-guard'


def hmac_key():
    """Per-host HMAC key, 0600, created on first use (Argus C4). None when it cannot be read or made."""
    path = os.environ.get('SECRET_GUARD_KEY') or os.path.expanduser(STATE_DIR + '/key')
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, 0o700)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as f:
                f.write(os.urandom(32).hex())
        except FileExistsError:
            pass
        st = os.stat(path)
        if st.st_mode & 0o077 or st.st_uid != os.getuid():
            return None
        key = open(path).read().strip()
        return key.encode() if len(key) >= 32 else None
    except Exception:
        return None


def hmac8(s, key):
    """Keyed fingerprint: safe to quote in a public incident, unlike a plain hash of a low-entropy value."""
    if key is None or not isinstance(s, str):
        return 'n/a'
    return hmac.new(key, s.encode('utf-8', 'replace'), hashlib.sha256).hexdigest()[:8]


def log(record):
    try:
        path = os.environ.get('SECRET_GUARD_LOG') or os.path.expanduser(STATE_DIR + '/hits.jsonl')
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, 0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'a') as f:
            f.write(json.dumps(record, sort_keys=True) + '\n')
    except Exception:
        pass


def now():
    return datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')


def pre(event):
    command = (event.get('tool_input') or {}).get('command', '')
    if not isinstance(command, str) or not command.strip():
        return None
    rule = analyze(command)
    if not rule:
        return None
    log({'ts': now(), 'event': 'deny', 'tool': event.get('tool_name', ''), 'rule': rule,
         'cmd_hmac8': hmac8(command, hmac_key()), 'session': event.get('session_id', '')})
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': reason(rule)}}


def post(event):
    found = []
    for s in strings_in(event.get('tool_response')):
        found.extend(scan(s))
    if not found:
        return None
    key = hmac_key()
    rules = sorted(set(r for r, _ in found))
    fps = sorted(set(hmac8(v, key) for _, v in found))
    command = (event.get('tool_input') or {}).get('command', '')
    log({'ts': now(), 'event': 'output-hit', 'tool': event.get('tool_name', ''), 'rules': rules, 'hmac8': fps,
         'cmd_hmac8': hmac8(command, key), 'session': event.get('session_id', '')})
    msg = ("secret-guard (wq-265): the last tool output looks like it contains a secret (rules: %s; hmac8: %s). "
           "Do NOT repeat, quote, summarise, store or commit that value, and do not re-run the command to look again. "
           "Treat it as exposed: log an incident naming only the rule and hmac8 (never a plain hash of the value), and "
           "tell Atlas so it can be rotated. If it is a false positive (a hash, a public key, a fake test value), say "
           "so in one line without quoting it." % (', '.join(rules), ', '.join(fps)))
    return {'decision': 'block', 'reason': msg,
            'systemMessage': 'secret-guard: possible secret in tool output (%s; hmac8 %s); logged, value not stored.'
                             % (', '.join(rules), ', '.join(fps)),
            'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': msg}}


def main():
    try:
        event = json.load(sys.stdin)
        kind = event.get('hook_event_name', 'PreToolUse')
        out = post(event) if kind == 'PostToolUse' else pre(event)
    except Exception:
        return 0
    if out:
        print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
