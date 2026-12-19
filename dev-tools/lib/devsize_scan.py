"""Discover and size one devsize view without following links or opening files."""

import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass, replace

import devjunk_scan
import devjunk_usage
from devfind_search import SENSITIVE


MAX_ENTRIES = 10_000
SYSTEM_TREES = {
    b"bin", b"boot", b"dev", b"etc", b"lib", b"lib64", b"proc", b"root",
    b"run", b"sbin", b"sys", b"usr", b"var",
}


@dataclass(frozen=True)
class Root:
    """Keep the original directory pinned across picker interactions."""

    path: bytes
    fd: int

    @property
    def name(self) -> bytes:
        """Show only the starting basename above the relative trail."""
        return os.path.basename(self.path)


@dataclass(frozen=True)
class Entry:
    """Raw basename and identity captured before sizing or navigation."""

    name: bytes
    kib: int
    is_dir: bool
    device: int
    inode: int


def _visible(name):
    return not name.startswith(b".") and not SENSITIVE.search(name)


def root_path(raw: str) -> bytes:
    """Reject broad or sensitive paths before opening any candidate directory."""
    home = os.fsencode(os.environ.get("HOME", ""))
    if not raw or ".." in raw.split("/") or not os.path.isabs(home):
        raise ValueError
    path = b"/" + os.path.abspath(os.fsencode(raw)).lstrip(b"/")
    parts = path.split(b"/")[1:]
    if (len(parts) < 2 or parts[0] in SYSTEM_TREES or not all(map(_visible, parts))
            or (parts[0] == b"home" and len(parts) == 2) or path == b"/tmp/opencode"):
        raise ValueError
    for base in (os.path.abspath(home), os.path.realpath(home)):
        base = b"/" + base.lstrip(b"/")
        if os.path.commonpath((base, path)) == path or path == os.path.join(base, b"dev"):
            raise ValueError
    if path == os.path.realpath(os.path.join(home, b"dev")):
        raise ValueError
    return path


@contextmanager
def open_root(raw: str):
    """Pin the validated root with no-follow checks on every component."""
    path = root_path(raw)
    with devjunk_scan.open_directory(path) as fd:
        yield Root(path, fd)


@contextmanager
def _walk(parent, trail):
    device = os.fstat(parent).st_dev
    fd = os.dup(parent)
    try:
        for entry in trail:
            if (not entry.is_dir or entry.device != device or not _visible(entry.name)
                    or b"/" in entry.name):
                raise ValueError
            child = os.open(entry.name, devjunk_scan.DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.stat(b".", dir_fd=fd, follow_symlinks=False)
            if (info.st_dev, info.st_ino) != (device, entry.inode):
                raise ValueError
        yield fd
    finally:
        os.close(fd)


def _rows(fd):
    device = os.fstat(fd).st_dev
    files, directories = [], []
    with os.scandir(fd) as entries:
        for count, item in enumerate(entries, 1):
            if count > MAX_ENTRIES:
                raise ValueError
            name = os.fsencode(item.name)
            if not _visible(name):
                continue
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if info.st_dev != device:
                continue
            if stat.S_ISDIR(info.st_mode):
                directories.append(Entry(name, 0, True, device, info.st_ino))
            elif stat.S_ISREG(info.st_mode):
                files.append(Entry(name, (info.st_blocks + 1) // 2, False, device, info.st_ino))

    def pin(entry):
        return _walk(fd, (entry,))

    directories.sort(key=lambda entry: entry.name)
    sizes = devjunk_usage.measure(directories, open_directory=pin, count_links=True)
    return files + [replace(entry, kib=size) for entry, size in zip(directories, sizes, strict=True)]


def scan(root: Root, trail: list[Entry]) -> list[Entry]:
    """Revalidate the whole trail and return allocated KiB descending, then raw names."""
    # Reopening also gives each return to the root a fresh directory offset.
    with devjunk_scan.open_directory(root.path) as current:
        pinned = os.fstat(root.fd)
        info = os.fstat(current)
        if (info.st_dev, info.st_ino) != (pinned.st_dev, pinned.st_ino):
            raise ValueError
        with _walk(current, trail) as fd:
            return sorted(_rows(fd), key=lambda entry: (-entry.kib, entry.name))
