#!/usr/bin/env python3
"""Drop the locked Sonos sockets from the HA scripts and the price automation (tsk-2026-12-26-102).

switch.sonos_port and switch.energy_socket_11 have their switch lock on, so HA shows them unavailable.
The tool removes the port from sonos_alles_uit and sonos_power_cycle, and the amplifier condition from the
subwoofer branch of extreme_price_mode. It does not touch the locks.

Load it (manned session): copy the live scripts.yaml and automations.yaml into an empty directory, run
`sonos_slot_patch.py <dir>` to see the diff and `--write` to apply it there, prove the files on the twin, then
`ha-cli.sh apply` to live and reload scripts and automations. Exit 2 means the live shape differs: nothing
was written, look before changing anything.
Test: python3 hack/ha/test_sonos_slot_patch.py
"""

import argparse
from contextlib import ExitStack
import difflib
from pathlib import Path
import re
import sys


def edit_block(text, header, boundary, edit):
    headers = list(re.finditer(r"^" + re.escape(header) + r"[ \t]*\r?$", text, re.M))
    if len(headers) != 1:
        raise ValueError(f"expected one {header!r} block, found {len(headers)}")
    start = headers[0].start()
    following = re.compile(boundary, re.M).search(text, headers[0].end())
    end = following.start() if following else len(text)
    return text[:start] + edit(text[start:end]) + text[end:]


PORT_ITEM = re.compile(r"^[ \t]+- switch\.sonos_port[ \t]*(?:\r?\n|\Z)", re.M)


def check_lists(block, name):
    # HA emits both indented lists and dashes aligned with the key.
    lines = [line for line in block.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    for i, line in enumerate(lines):
        key = re.fullmatch(r"\s*(?:-\s+)?entity_id:(?:\s*(\[\s*\]))?\s*(?:#.*)?", line)
        if not key:
            continue
        if key.group(1):
            raise ValueError(f"{name} empty entity_id list")
        following = lines[i + 1] if i + 1 < len(lines) else ""
        item = re.match(r"[ \t]*- +[^\s#]", following)
        if not item or following.index("-") < line.index("entity_id"):
            raise ValueError(f"{name} empty or unexpected entity_id list")


def edit_script(block, expected):
    name = block.splitlines()[0]
    block, count = PORT_ITEM.subn("", block)
    if count not in (0, expected):
        raise ValueError(f"{name} expected {expected} or 0 port items, found {count}")
    if "sonos_port" in block:
        raise ValueError(f"{name} unexpected remaining sonos_port reference")
    check_lists(block, name)
    block = block.replace("{{ 15 }}", "{{ 14 }}")
    return re.sub(r"\b15 Sonos-stekkers\b", "14 Sonos-stekkers", block)


def patch_scripts(text):
    for name, count in (("sonos_alles_uit:", 1), ("sonos_power_cycle:", 2)):
        text = edit_block(text, name, r"^[^ \t\r\n]", lambda block: edit_script(block, count))
    return text


# A YAML fold can be physical whitespace or the two characters backslash and n.
GAP = r"(?:\s|\\n)*"


def tokens(*parts):
    return GAP.join(map(re.escape, parts))


SUBWOOFER = tokens("[", "subwoofer", "]", "if", "not", "is_state", "(", "'media_player.woonkamer'")
# Count even differently quoted calls so they cannot pass as already patched.
SOCKET = tokens("is_state", "(") + GAP + r"""(?:'|\\?")switch\.energy_socket_11(?:'|\\?")"""
PLAYING = SUBWOOFER + GAP + tokens(",", "'playing'", ")")
OFF = tokens("and", "is_state", "(", "'switch.energy_socket_11'", ",", "'off'", ")")
ELSE = tokens("else", "[", "]")
CONDITION = re.compile(PLAYING + r"(?P<remove>(?:\s|\\n)+" + OFF + r")(?=" + GAP + ELSE + r")")
DESCRIPTION = re.compile(r"^  description:[ \t]*'(?:[^']|'')*'", re.M)
PHRASE = re.compile(r"\s+en\s+de\s+platenspeler-versterker\s+uit\s+is(?=;)")


def edit_automation(block):
    calls = len(re.findall(SOCKET, block))
    if calls == 0:
        if not re.search(SUBWOOFER, block):
            raise ValueError("extreme_price_mode missing subwoofer expression")
    else:
        match = CONDITION.search(block)
        if calls != 1:
            raise ValueError(f"extreme_price_mode expected one energy_socket_11 check, found {calls}")
        if not match:
            raise ValueError("extreme_price_mode unexpected energy_socket_11 condition")
        start, end = match.span("remove")
        block = block[:start] + block[end:]
    return DESCRIPTION.sub(lambda m: PHRASE.sub("", m.group()), block)


def patch_automations(text):
    return edit_block(text, "- id: extreme_price_mode", r"^- ", edit_automation)


def print_diff(name, before, after):
    for line in difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                     fromfile="a/" + name, tofile="b/" + name):
        sys.stdout.write(line)
        if not line.endswith("\n"):
            print("\n\\ No newline at end of file")


def write_changes(changes):
    # Check every destination before truncating any of them.
    with ExitStack() as stack:
        outputs = []
        for path, before, after in changes:
            handle = stack.enter_context(path.open("r+b"))
            if handle.read() != before.encode("utf-8"):
                raise ValueError(f"{path} changed during validation")
            outputs.append((handle, after))
        for handle, after in outputs:
            handle.seek(0)
            handle.write(after.encode("utf-8"))
            handle.truncate()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("config_dir", type=Path)
    parser.add_argument("--write", action="store_true", help="apply the changes after validating both files")
    args = parser.parse_args()

    changes = []
    try:
        for name, patch in (("scripts.yaml", patch_scripts), ("automations.yaml", patch_automations)):
            path = args.config_dir / name
            try:
                before = path.read_bytes().decode("utf-8")
                after = patch(before)
            except ValueError as exc:
                raise ValueError(f"{path}: {exc}") from exc
            if before != after:
                changes.append((path, before, after))
        if args.write:
            write_changes(changes)
    except (ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 2

    if not changes:
        print("already patched")
    for path, before, after in changes:
        print_diff(path.name, before, after)
    return 0


if __name__ == "__main__":
    sys.exit(main())
