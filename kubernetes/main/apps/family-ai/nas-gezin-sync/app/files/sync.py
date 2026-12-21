#!/usr/bin/env python3
"""nas-gezin-sync: copies NAS shares (read-only mounts) into one profile workspace (tsk-2026-09-26-005).

Usage: sync.py <workspace dir> <share dir>:<target name> ...

- Never deletes, never replaces a file that is newer than the share's copy.
- The agent in the profile owns the workspace, so nothing in it is trusted: every directory is opened relative to its
  parent with O_NOFOLLOW and a file is written under a temporary name and renamed. A symlink is never followed.
- From the share only regular files are read; symlinks, pipes and devices are ignored.
- Limits: size per file, total size per target, number of files and directories together, and free space that must stay on the volume.
- The log has counts only, never a file name. Exit 1 when something was refused or a limit was hit, so the Job shows it.
"""
import os
import stat
import sys

MAX_FILE = 50 * 1024 * 1024
MAX_TOTAL = 500 * 1024 * 1024
MAX_FILES = 5000
MAX_DEPTH = 20
MIN_FREE = 512 * 1024 * 1024
TMP = ".nas-gezin-sync.tmp"
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class Limit(Exception):
    pass


def open_dir(parent, name):
    """Opens a directory in the workspace, made when missing. Returns (fd, 1 if new else 0)."""
    new = 1
    try:
        os.mkdir(name, 0o755, dir_fd=parent)
    except FileExistsError:
        new = 0
    return os.open(name, DIR, dir_fd=parent), new


def exists(parent, name):
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def usage(fd, depth=0):
    """Bytes and entries (files and directories) already in a target; symlinks are not followed."""
    size = files = 0
    if depth > MAX_DEPTH:
        return size, files
    for name in os.listdir(fd):
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            try:
                sub = os.open(name, DIR, dir_fd=fd)
            except OSError:
                continue
            try:
                s, n = usage(sub, depth + 1)
            finally:
                os.close(sub)
            size, files = size + s, files + n + 1
        else:
            size, files = size + st.st_size, files + 1
    return size, files


def copy_file(sfd, dfd, name, c):
    src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=sfd)
    try:
        st = os.fstat(src)
        if not stat.S_ISREG(st.st_mode):
            return
        if st.st_size > MAX_FILE:
            c["too_big"] += 1
            return
        old = 0
        new_file = 1
        try:
            have = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            if not stat.S_ISREG(have.st_mode):
                c["refused"] += 1
                return
            if have.st_mtime_ns >= st.st_mtime_ns:
                return
            old, new_file = have.st_size, 0
        except FileNotFoundError:
            pass
        if c["bytes"] - old + st.st_size > MAX_TOTAL or c["files"] + new_file > MAX_FILES:
            raise Limit("total")
        fs = os.fstatvfs(dfd)
        if fs.f_bavail * fs.f_frsize - st.st_size < MIN_FREE:
            raise Limit("free space")
        try:
            os.unlink(TMP, dir_fd=dfd)
        except FileNotFoundError:
            pass
        out = os.open(TMP, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=dfd)
        try:
            left = st.st_size  # a file that grows while it is read is cut here and picked up next time
            while left > 0:
                block = os.read(src, min(left, 1 << 20))
                if not block:
                    break
                view = memoryview(block)
                while view:
                    view = view[os.write(out, view):]
                left -= len(block)
            os.utime(out, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.close(out)
            out = -1
            os.rename(TMP, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            if out >= 0:
                os.close(out)
            try:
                os.unlink(TMP, dir_fd=dfd)
            except OSError:
                pass
            raise
        c["bytes"] += st.st_size - old
        c["files"] += new_file
        c["copied"] += 1
    finally:
        os.close(src)


def copy_tree(sfd, dfd, c, depth=0):
    if depth > MAX_DEPTH:
        c["refused"] += 1
        return
    for name in sorted(os.listdir(sfd)):
        if name == TMP:
            continue
        try:
            st = os.stat(name, dir_fd=sfd, follow_symlinks=False)
            if stat.S_ISREG(st.st_mode):
                copy_file(sfd, dfd, name, c)
            elif stat.S_ISDIR(st.st_mode):
                sub = os.open(name, DIR, dir_fd=sfd)
                try:
                    if c["files"] >= MAX_FILES and not exists(dfd, name):
                        raise Limit("total")
                    target, new = open_dir(dfd, name)
                    c["files"] += new
                    try:
                        copy_tree(sub, target, c, depth + 1)
                    finally:
                        os.close(target)
                finally:
                    os.close(sub)
        except OSError:
            c["refused"] += 1


def main(argv):
    if len(argv) < 2 or any(":" not in p for p in argv[1:]):
        print("usage: sync.py <workspace> <share>:<target> ...", file=sys.stderr)
        return 2
    rc = 0
    root = os.open(argv[0], os.O_RDONLY | os.O_DIRECTORY)
    for pair in argv[1:]:
        src, target = pair.rsplit(":", 1)
        c = dict.fromkeys(("copied", "too_big", "refused", "bytes", "files"), 0)
        why = "ok"
        if "/" in target or target in ("", ".", ".."):
            print("bad target name", file=sys.stderr)
            return 2
        try:
            sfd = os.open(src, os.O_RDONLY | os.O_DIRECTORY)
            dfd, _ = open_dir(root, target)
            c["bytes"], c["files"] = usage(dfd)
            copy_tree(sfd, dfd, c)
        except Limit as e:
            why = f"stopped: {e} limit"
        except OSError as e:
            why = f"failed: errno {e.errno}"
        if why != "ok" or c["refused"]:
            rc = 1
        print(f"nas-gezin-sync target={target} {why} copied={c['copied']} too_big={c['too_big']} refused={c['refused']} files={c['files']} bytes={c['bytes']}")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
