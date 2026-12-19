"""Discover generated directories without following links or reading file contents."""

import os
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass

from devfind_search import CONFIG_DIRS, ROOTS, SENSITIVE


MAX_ENTRIES = 1_000_000
MAX_DEPTH = 32
MAX_ARTIFACTS = 4096
ARTIFACTS = {b"node_modules", b"target", b".next", b"dist", b"build"}
EXCLUDE = {b"cache", b"caches", b"__pycache__", b"CVS", b"vendor", b"venv"}
DIRECTORY_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY


@dataclass(frozen=True)
class Artifact:
    """Raw relative path and directory identity captured before sizing."""

    label: str
    root: bytes
    relative: bytes
    device: int
    inode: int

    @property
    def path(self) -> bytes:
        """Unescaped sort key, independent of the absolute root."""
        return self.label.encode() + b"/" + self.relative


def _visible(name):
    return (not name.startswith(b".") and name not in EXCLUDE
            and not name.endswith(b".git") and not SENSITIVE.search(name))


def _eligible(label, parents, name):
    if parents and parents[-1] == b".config":
        return name in CONFIG_DIRS
    if name == b".config":
        return label == "dotfiles" and len(parents) <= 1
    return name == b".next" or _visible(name)


def _root_path(label):
    home = os.environ.get("HOME", "")
    if label not in ROOTS or not os.path.isabs(home):
        raise ValueError
    raw = os.environ.get(f"DEVJUNK_{label.upper()}_ROOT", os.path.join(home, ROOTS[label]))
    parts = [part for part in os.fsencode(raw).split(b"/") if part]
    if not raw.startswith("/") or len(parts) < 2 or parts[0] in (b"dev", b"proc", b"sys"):
        raise ValueError
    root = b"/" + b"/".join(parts)
    if label == "dotfiles" and parts[-1] == b".dotfiles":
        parts.pop()
    if not all(map(_visible, parts)):
        raise ValueError
    for base in (os.path.abspath(home), os.path.realpath(home)):
        base = b"/" + os.fsencode(base).lstrip(b"/")
        if os.path.commonpath((base, root)) == root or root == os.path.join(base, b"dev"):
            raise ValueError
    if root == os.fsencode(os.path.realpath(os.path.join(home, "dev"))):
        raise ValueError
    return root


@contextmanager
def open_directory(root, parts=()):
    """Yield a no-follow directory fd for a prevalidated absolute root and
    relative parts, rejecting device changes below the root.
    """
    # Keep only the current ancestor pinned, even for very long configured paths.
    root_parts = root.split(b"/")[1:]
    fd = os.open("/", DIRECTORY_FLAGS)
    try:
        for depth, part in enumerate((*root_parts, *parts), 1):
            child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
            if depth == len(root_parts):
                # Looking up "." checks search permission even in empty directories.
                device = os.stat(b".", dir_fd=fd).st_dev
            elif depth > len(root_parts) and os.fstat(fd).st_dev != device:
                raise ValueError
        yield fd
    finally:
        os.close(fd)


def _open_roots(stack, label):
    roots = {}
    for name in ROOTS if label is None else [label]:
        root = _root_path(name)
        if root in roots:
            continue
        try:
            fd = stack.enter_context(open_directory(root))
        except FileNotFoundError:
            if label is not None or f"DEVJUNK_{name.upper()}_ROOT" in os.environ:
                raise
            continue
        roots[root] = name, fd
    if not roots:
        raise ValueError
    # Validate even shadowed roots, but walk only the outermost containers.
    return [(name, root, fd) for root, (name, fd) in roots.items()
            if not any(root.startswith(other + b"/") for other in roots)]


def discover(label: str | None) -> list[Artifact]:
    """Return outermost generated directories in raw labeled path order."""
    artifacts = []
    examined = 0

    def visit(name, root, fd, parents):
        nonlocal examined
        device = os.fstat(fd).st_dev
        with os.scandir(fd) as entries:
            for entry in entries:
                examined += 1
                if examined > MAX_ENTRIES:
                    raise ValueError
                part = os.fsencode(entry.name)
                if not _eligible(name, parents, part):
                    continue
                info = os.stat(part, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode) or info.st_dev != device:
                    continue
                if len(parents) >= MAX_DEPTH:
                    raise ValueError
                parts = (*parents, part)
                if part in ARTIFACTS:
                    if len(artifacts) >= MAX_ARTIFACTS:
                        raise ValueError
                    artifacts.append(Artifact(name, root, b"/".join(parts), device, info.st_ino))
                    continue
                child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
                try:
                    current = os.stat(b".", dir_fd=child)
                    if (current.st_dev, current.st_ino) != (device, info.st_ino):
                        raise ValueError
                    visit(name, root, child, parts)
                finally:
                    os.close(child)

    with ExitStack() as stack:
        for name, root, fd in _open_roots(stack, label):
            visit(name, root, fd, ())
    return sorted(artifacts, key=lambda artifact: artifact.path)


@contextmanager
def open_artifact(artifact: Artifact):
    """Pin a discovered directory for sizing, rejecting path or identity changes."""
    parts = artifact.relative.split(b"/")
    if (_root_path(artifact.label) != artifact.root or len(parts) > MAX_DEPTH
            or parts[-1] not in ARTIFACTS or any(part in ARTIFACTS for part in parts[:-1])):
        raise ValueError
    for index, part in enumerate(parts):
        if not part or not _eligible(artifact.label, parts[:index], part):
            raise ValueError
    with open_directory(artifact.root, parts) as fd:
        info = os.stat(b".", dir_fd=fd)
        if (info.st_dev, info.st_ino) != (artifact.device, artifact.inode):
            raise ValueError
        yield fd
