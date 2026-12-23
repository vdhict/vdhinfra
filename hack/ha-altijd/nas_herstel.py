#!/usr/bin/env python3
"""Inspect and repair a stopped NAS lock server's record and mark."""
import argparse
import json
import os
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

import nas_cas
from lease import Record


@dataclass
class Status:
    seq: Optional[int] = None
    mark: Optional[int] = None
    fence: int = 0
    ttl: float = 90
    verdict: str = "ok"


def _paths(data_dir, mark_dir):
    for directory in (data_dir, mark_dir):
        if not directory or not Path(directory).is_dir():
            raise NotADirectoryError(f"expected an existing directory: {directory}")
    return Path(data_dir) / "lock.json", Path(mark_dir) / "mark"


def _read(path):
    try:
        if path.is_symlink():
            raise ValueError(f"refusing symbolic link: {path}")
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _inspect(record, mark):
    state = Status()
    try:
        if mark is not None:
            state.mark = nas_cas._int(int(mark.decode().strip()))
    except ValueError:
        state.verdict = "mark damaged"

    try:
        if record is not None:
            obj = json.loads(record.decode())
            fields = obj.get("record") if isinstance(obj, dict) else None
            # Salvage independent fields even if another field fails server validation.
            if isinstance(fields, dict):
                fence, ttl = fields.get("fence"), fields.get("ttl_s")
                if type(fence) is int and fence >= 0:
                    state.fence = fence
                if type(ttl) in (int, float) and 0 < ttl < 1e9:
                    state.ttl = ttl
            state.seq = nas_cas._int(obj["seq"])
            rec = nas_cas._record_from(obj["record"])
            if (state.seq == 0) != (rec is None):
                raise ValueError("seq and record disagree")
    except (ValueError, KeyError, TypeError, RecursionError):
        state.verdict = "record damaged"

    if record is None:
        state.verdict = "both gone" if mark is None else "record gone"
    elif mark is None:
        state.verdict = "mark gone"
    elif state.verdict == "ok" and state.seq != state.mark:
        state.verdict = "record older than mark" if state.seq < state.mark else "record newer than mark"
    return state


def status(data_dir, mark_dir):
    record, mark = _paths(data_dir, mark_dir)
    return _inspect(_read(record), _read(mark))


def _backup(path, contents, epoch):
    if contents is None:
        return
    while True:
        try:
            copy = path.with_name(f"{path.name}.voor-herstel-{epoch}")
            f = copy.open("xb")
            break
        except FileExistsError:
            epoch += 1
    with f:
        f.write(contents)
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def repair(data_dir, mark_dir, beide_weg=False, min_seq=None):
    """min_seq: the highest sequence number a client or the metrics ever saw. Needed when record and mark were
    rolled back together: they agree, so the status is ok, but every client that saw more refuses them."""
    record, mark = _paths(data_dir, mark_dir)
    core = nas_cas.CasCore(data_dir, mark_dir, create_dirs=False)
    try:
        old_record, old_mark = _read(record), _read(mark)
        state = _inspect(old_record, old_mark)
        if state.verdict == "ok" and (min_seq is None or min_seq <= state.seq):
            raise RuntimeError("record and mark are ok; only --min-seq above the record seq repairs them")
        if state.verdict == "both gone" and not beide_weg:
            raise RuntimeError("both gone, check both paths before using --beide-weg")

        now = int(time.time())
        _backup(record, old_record, now)
        _backup(mark, old_mark, now)
        seq = max(state.seq or 0, state.mark or 0, now, min_seq or 0) + 1
        new = Record("herstel", max(state.fence, now) + 1, 0, state.ttl)
        body = json.dumps({"seq": seq, "record": asdict(new)})
        # Use the server's durable replacements. Even a lone mark stays in place until replaced.
        core._replace("mark", str(seq))
        core._replace("lock.json", body)
        # Reload as at server startup, keeping the same flock through verification.
        core._mark = core._read_mark()
        if core.get() != (seq, new):
            raise RuntimeError("verification failed, unexpected record after repair")
        return seq
    finally:
        core._flock.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "repair"):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument("--data-dir", required=True)
        command.add_argument("--mark-dir", required=True)
        if name == "repair":
            command.add_argument("--beide-weg", action="store_true", help="recover even if both files are missing")
            command.add_argument("--min-seq", type=int,
                                 help="highest sequence number ever seen; write above it, also when status is ok")
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            state = status(args.data_dir, args.mark_dir)
            print(f"record seq={state.seq} mark={state.mark} verdict={state.verdict}")
            return int(state.verdict != "ok")
        seq = repair(args.data_dir, args.mark_dir, args.beide_weg, args.min_seq)
        print(f"verified seq={seq} owner=herstel")
        return 0
    except (OSError, RuntimeError, ValueError, nas_cas.Refused) as exc:
        print(f"{args.command} failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
