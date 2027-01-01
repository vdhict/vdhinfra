"""family-ai hermes log scrub (chg-2026-09-26-001, Mack addendum 3 point 5d).

Loaded by Python via PYTHONPATH=/opt/family-ai-py (as sitecustomize.py) in the hermes app
container. Hermes' web providers log search queries and full request URLs: the SearXNG
provider at INFO ("SearXNG search '<query>'"), and on any HTTP error at WARNING with the
exception text, which carries the full URL incl. ?q=<query>. WARNING reaches stdout -> Loki;
INFO reaches logs/agent.log on the PVC (backed up). Here, without touching the bundle:
  * the web-provider loggers and tools.web_tools are raised to WARNING (the INFO query
    lines are never emitted);
  * agent.turn_context is raised to WARNING (L12l): its INFO "conversation turn ..." line
    carries the first 80 characters of every user message (agent/turn_context.py:1052,
    hermes-agent v2026.9.24) into logs/agent.log. agent/turn_context_compaction.py:23
    logs under the same logger name, so its INFO lines (idle/preflight compression
    decisions: token counts, thresholds, session id; no user text) are suppressed too.
    WARNING lines from both files still reach the log;
  * tools.web_result_cache is raised to WARNING (L12l): on a cache hit it logs the search
    query (tools/web_result_cache.py:103, %r) and the extracted URL (:277) at INFO.
    The other INFO loggers were surveyed on all three profiles (agent.conversation_loop:
    model/token/latency counters; hermes_cli.model_catalog: fetch failures) and carry
    no user text;
  * msg= / reply_to_text= (user message text) and the webhook "Response for" text and the
    vision/image tool prompts are dropped (502);
  * provider error text (it can repeat the question) is dropped from log records and printed status lines (502);
  * a quoted value after query:/q: (any level, e.g. plugins/web/ddgs/provider.py:200
    "... for query: %r" at WARNING - ddgs is not an active backend here) becomes
    '[redacted]' (L12l, land-12f residual);
  * every log record, any logger/level: URLs are cut to scheme://host/[redacted] and
    q=/query=/search= values become [redacted]; exception arguments and tracebacks retain only
    class names, HTTP status, OS error numbers and paths, and frame locations.
Shadows Debian's /usr/lib/python3.13/sitecustomize.py, whose only job (apport hook) is
chained below.
"""
import logging
import os
import re
import sys
from collections.abc import Mapping

_URL = re.compile(r"""(?i)\b((?:https?|wss?)://[^/\s'"<>?#]+)[^\s'"<>]*""")
_QS = re.compile(r"""(?i)\b(q|query|search|srsearch|text|wd|p)=(?!['"])[^&\s'"<>]*""")
# a quoted bare value after query: / q: / query= (L12l): "for query: 'x'" -> "for query: '[redacted]'"
# The closing quote may already be cut off by _ERR (Argus 590-1): an open quote that runs into [redacted] counts too.
_QQ = re.compile(r"""(?i)\b(query|q)(\s*[:=]\s*)(['"])(?:(?!\3)[^\n])*(?:\3|(?=\[redacted\]))""")
# tsk-2026-12-23-502 (same rules as base/): Hermes logs the first 80 characters of a user message as msg=%r
# (agent.turn_context "conversation turn"; v0.22.5 also gateway.run "inbound message", with reply_to_text=%r), and the
# v0.22.5 webhook adapter logs the start of a reply, which can repeat the message. v0.23.6 logs lengths in the last two;
# the rules stay as a second lock. Everything from the text to the end of the record is dropped.
_MSG = re.compile(r"""(?s)\b(msg|reply_to_text)=['"].*""")
_REPLY = re.compile(r"(?s)(\[webhook\] Response for [^\n]*?): .*")
# tsk-2026-12-23-502 (Argus 524-2): a model-server error can echo the question, in any shape. Hermes logs that provider
# text after these markers; the marker, the status, the trailing counters and the exception class stay, the text goes.
_ERR = re.compile(
    r"(?s)(?P<head>Streaming failed before delivery: |Non-retryable client error: |unmask probe failed: |\bsummary="
    r"|\bFinal error: |API call failed after \d+ retries\. |Retrying API call [^\n]*? error=|\bHTTP \d{3}: "
    r"|Error code: \d{3} - |Error during (?:local message processing after )?API call #\d+: "
    # an error event after the answer has started (chat_completion_helpers / stream monitor): no status code at all
    r"|undelivered stream failure: |after partial delivery, not retrying: |surfaced warning to user: "
    r"|transcript is already over budget\): |where the stream died: "
    # Argus 639-1: other lines that log the exception of a model call or agent turn, without a status code
    r"|Failed to get summary response: |unmask probe surfaced the underlying error: "
    r"|unmask probe response could not be replayed: |auxiliary Responses API call failed: "
    r"|streamed (?:async )?request failed \(|retrying once on the same provider before fallback: "
    r"|skipping same-provider retry and falling back: |Background memory/skill review failed: "
    r"|Failed to generate context summary: |non-JSON response\. provider=[^\n]*? err="
    r"|Session hygiene auto-compress failed: |Manual compress failed: |micro-summarization call failed: "
    r"|Micro-compaction failed: |MoA (?:reference|aggregator) model [^\n]*? failed: |Title generation failed: "
    r"|Auto-title failed \([^\n]*?\): |auto-title failure suppressed \(not user-visible\): [^\n:]*: "
    r"|LLM call failed after [\d.]+s \(\w+: |goal (?:judge|draft): API call failed \("
    r"|Memory query rewrite failed: |audio tag rewrite failed; using [^\n]*?: |schema-retry turn failed: "
    r"|vision pre-analysis failed \(|Vision auto-analysis error: |vision enrichment failed: "
    r"|/btw side question failed: |reply sanitized for chat\. Detail: |Error running agent for [^\n]*?: "
    r"|failed during SSE streaming: |Agent crashed mid-stream for [^\n]*?: |(?P<retry>\berror_type=\w+ error=))"
    r"(?P<status>(?:Error code: \d{3} - |HTTP \d{3}: )?)"
    r".*?(?P<tail>(?:\. Further summary attempts paused for \d+ seconds\.|\), escalating|\); retrying non-streaming"
    # Only the retry marker owns these counters. Other errors can echo arbitrary upstream text.
    r"|(?(retry) http_status=[\w-]+ bytes=\d+ chunks=\d+ elapsed=[\d.]+s ttfb=\S+ serving_provider=\S+"
    r" finish_reason_seen=\S+ upstream=\[[^\]\n]*\]))?"
    r"(?: \| provider=\S+ model=\S+ msgs=\S+ tokens=\S+)?(?: \[\w+(?:Error|Exception|Timeout)\])?)\Z")
# the same text is also print()ed, without a log record: lines with one of Hermes' signs. A cross-mark line is an error
# line with a free label, so it is cut after its first ": " or dash; the other signs only after a known marker
# (Argus 590-2: not every provider error carries a status code).
_PRINT = re.compile(
    "(?s)^([^\\n]*?(?:\u274c[^\\n]*?(?:: | \u2014 )"
    "|(?:\u26a0|\U0001f480|\U0001f4dd|\U0001f50c|\U0001f4cb)[^\\n]*?(?:\\bHTTP \\d{3}: |Error code: \\d{3} - |Provider message: "
    "|Final error: |Details: |Error: |\\bfailed(?: \\([^)\\n]*\\))?: |Invalid API response [^\\n]*?: ))"
    "(?:Error code: \\d{3} - |HTTP \\d{3}: )?).*?(\\n?)\\Z")
# Argus 524-3 / 582-3 (same rule as base/): the vision and image tools log the start of the prompt at INFO.
_PROMPT = re.compile(r"(?s)^(User prompt: |(?:Generating|Editing) image with .*?\bprompt: ).*")
# asyncio embeds the exception repr in Task/Future text. Its arguments can span lines and contain closing delimiters.
_EXCEPTION_REPR = re.compile(r"(?s)\b(exception=[\w.]+\().*")


def _redact(text: str) -> str:
    text = _EXCEPTION_REPR.sub(r"\1[redacted])", text)
    text = _PROMPT.sub(r"\1[redacted]", text)
    text = _ERR.sub(r"\g<head>\g<status>[redacted]\g<tail>", text)
    text = _REPLY.sub(r"\1: [redacted]", _MSG.sub(r"\1='[redacted]'", text))
    text = _QQ.sub(r"\1\2\3[redacted]\3", _URL.sub(r"\1/[redacted]", text))
    return _QS.sub(r"\1=[redacted]", text)


def _exception_label(error):
    name = type(error).__name__
    response = None
    try:
        response = getattr(error, "response", None)
    except Exception:
        pass
    for source in (error, response):
        for attr in ("status_code", "status", "code"):
            try:
                status = getattr(source, attr, None)
                if isinstance(status, int):
                    status = str(int(status))
                if type(status) is str and re.fullmatch(r"[1-5][0-9]{2}", status):
                    return f"{name} HTTP {status}"
            except Exception:  # provider properties can fail
                continue
    if isinstance(error, OSError):
        if type(error.errno) is int:
            name += f" [Errno {error.errno}]"
        for path in (error.filename, error.filename2):
            if type(path) in (str, bytes):
                name += f" {path!r}"
    return name


def _safe_arg(value):
    if isinstance(value, BaseException):
        return _exception_label(value)
    if isinstance(value, Mapping):
        return {_safe_arg(k): _safe_arg(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(_safe_arg(v) for v in value)
    if isinstance(value, list):
        return [_safe_arg(v) for v in value]
    if isinstance(value, set):
        return {_safe_arg(v) for v in value}
    if isinstance(value, frozenset):
        return frozenset(_safe_arg(v) for v in value)
    return value


# Formatter appends exc_text and stack_info after getMessage(). Keep only frame
# locations, never source lines, exception chains, notes or cached exception text.
_STACK_FRAME = re.compile(r'^  File "[^"\n]+", line [0-9]+, in (?:\w+|<\w+>)$', re.MULTILINE)


def _factory(*args, **kwargs):
    try:
        record = _orig_factory(*args, **kwargs)
        record.msg = _safe_arg(record.msg)
        record.args = _safe_arg(record.args)
        msg = _redact(record.getMessage())
        record.exc_text = None
        if record.exc_info and record.exc_info[0] is not None:
            cls, error, tb = record.exc_info
            label = _exception_label(error) if isinstance(error, BaseException) else cls.__name__
            msg += f" [{_redact(label)}]"
            frames = []
            while tb is not None:
                code = tb.tb_frame.f_code
                frames.append(f'  File "{code.co_filename}", line {tb.tb_lineno}, in {code.co_name}')
                tb = tb.tb_next
            record.exc_text = _redact("\n".join(frames)) or None
        if record.stack_info:
            record.stack_info = _redact("\n".join(_STACK_FRAME.findall(record.stack_info))) or None
        record.msg, record.args, record.exc_info = msg, (), None
        return record
    except Exception:  # cyclic containers, broken formatters or record factories
        def field(index, key, default):
            value = args[index] if index < len(args) else kwargs.get(key)
            return value if type(value) is type(default) else default

        try:
            return logging.LogRecord(field(0, "name", "logscrub"), field(1, "level", logging.ERROR),
                                     field(2, "pathname", ""), field(3, "lineno", 0), "[redacted]", (), None)
        except Exception:
            return logging.LogRecord("logscrub", logging.ERROR, "", 0, "[redacted]", (), None)


def _scrub_prints(stream):
    write = stream.write

    def scrubbed(text):
        if isinstance(text, str) and not text.isascii():  # every sign in _PRINT is non-ASCII
            write(_PRINT.sub(r"\1[redacted]\2", text))
            return len(text)
        return write(text)

    stream.write = scrubbed


try:
    _orig_factory = logging.getLogRecordFactory()
    logging.setLogRecordFactory(_factory)
    for _stream in (sys.stdout, sys.stderr):
        if _stream is not None:
            _scrub_prints(_stream)
    # tools.web_tools logs "Web search via <backend>: '<query>'" at INFO (land-12e finding);
    # agent.turn_context logs "conversation turn ... <user message preview>" at INFO (L12l);
    # tools.web_result_cache logs "web_search cache hit: <query>" at INFO (L12l)
    # Hermes v0.23 (tsk-2026-11-13-108): modules may run inside the hermes_agent package, so the logger is named
    # "hermes_agent.agent.turn_context" and a level set on "agent.turn_context" no longer applies (hermes_logging.py
    # canonical_logger_name strips the prefix only for display). Every name is therefore set under both spellings,
    # and agent.turn_context_compaction (same line family) is added.
    _NAMES = ("plugins.web.searxng.provider", "plugins.web.firecrawl.provider", "plugins.web._common",
              "tools.web_tools", "agent.turn_context", "agent.turn_context_compaction", "tools.web_result_cache")
    for _name in _NAMES:
        for _full in (_name, "hermes_agent." + _name):
            logging.getLogger(_full).setLevel(logging.WARNING)
except Exception:  # site.py would swallow the error and continue unfiltered
    try:
        os.write(2, b"logscrub: install failed\n")
    finally:
        os._exit(78)

try:  # Debian's sitecustomize, which this file shadows
    import apport_python_hook  # type: ignore
except ImportError:
    pass
else:
    apport_python_hook.install()
