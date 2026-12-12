#!/usr/bin/python3 -I
"""Exercise devjunk with synthetic roots, private tools and a pseudo-terminal."""

import json
import os
from pathlib import Path
import pty
import re
import shutil
import subprocess
import sys
import tempfile
import termios
import unittest
from unittest import mock


CLI = Path(__file__).resolve().parents[1] / "bin/devjunk"
sys.dont_write_bytecode = True
sys.path.insert(0, str(CLI.parents[1] / "lib"))
import devjunk_scan

STUB = r"""#!/usr/bin/python3 -I
import json, os, re, sys
from pathlib import Path
tool = Path(__file__).name
base = Path(__file__).parent.parent
args = sys.argv[1:]
config = json.loads((base / "config").read_text())
mode = config[tool]
if (any(k.startswith(("FZF_", "BASH_FUNC_")) or k in
        ("BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS", "CDPATH") for k in os.environ)
        or not all(map(os.path.isabs, os.get_exec_path()))):
    (base / "unsafe").touch()

def record(data):
    with (base / "calls").open("a") as log:
        print(json.dumps([tool, data]), file=log)
"""

SCANNER = r"""
if tool == "bdu" and args == ["--version"]:
    record(args)
    if mode in ("swap-dir", "swap-link"):
        folder = base / "home/dev/projects/build"
        folder.rename(base / mode)
        if mode == "swap-dir":
            folder.mkdir()
        else:
            folder.symlink_to(base / mode)
    if mode == "version-noise":
        print("private-diagnostic", file=sys.stderr)
    print("bdu 0.1.2" if mode == "version" else "bdu 0.1.1",
          end="" if mode == "version-truncated" else "\n")
    sys.exit()
flags = ["--no-tui", "-sk", "-x", "--"] if tool == "bdu" else ["-skPx", "--"]
paths = args[len(flags):]
if (args[:len(flags)] != flags or not 1 <= len(paths) <= 64
        or not all(re.fullmatch(r"/proc/self/fd/[0-9]+/\.", p)
                   and os.path.isdir(p) for p in paths)):
    (base / "unsafe").touch()
    sys.exit(2)
record([str(Path(os.readlink(p[:-2])).relative_to(base)) for p in paths])
if mode == "real":
    os.execv("/usr/bin/du", ["du", *args])
if mode == "alarm":
    os.execv("/bin/bash", ["bash", "-p", "-c", 'kill -ALRM "$PPID"'])
sizes = config["sizes"] or [23 if tool == "bdu" else 17] * len(paths)
rows = [f"{size}\t{path}\n" for size, path in zip(sizes, paths, strict=True)]
if mode == "partial":
    rows.pop()
elif mode == "extra":
    rows.append(rows[0])
elif mode == "overlong":
    rows.append("x" * 8192)
elif mode == "reverse":
    rows.reverse()
elif mode == "truncated":
    rows[-1] = rows[-1][:-1]
elif mode == "operand":
    rows[0] = "7\tprivate-diagnostic\n"
elif mode == "noise":
    print("private-diagnostic", file=sys.stderr)
elif mode in ("1.5", "-1", "123456789012345678"):
    rows[0] = mode + "\t" + paths[0] + "\n"
sys.stdout.write("".join(rows))
if mode == "error" or mode == "last" and len(paths) == 1:
    sys.exit(1)
"""

FZF = r"""
record(args)
data = sys.stdin.buffer.read()
(base / "rows").write_bytes(data)
row = data.splitlines(keepends=True)[-1]
if mode == "cancel":
    sys.exit(130)
if mode == "forge":
    row = b"  99 KiB  projects/invented/build\n"
elif mode == "size":
    row = b"9" + row
elif mode == "double":
    row += row
elif mode == "truncated":
    row = row[:-1]
elif mode == "empty":
    row = b""
sys.stdout.buffer.write(row)
if mode == "error":
    sys.exit(1)
"""


class Devjunk(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="devjunk-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "home"
        self.projects = self.home / "dev/projects"
        self.projects.mkdir(parents=True)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.env = dict(HOME=str(self.home), TMPDIR=str(self.base), PATH=str(self.bin),
                        SHELL="/bin/bash", LC_ALL="C.UTF-8", TERM="xterm-256color")
        self.stub("du", SCANNER)

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(STUB + body + "\n")
        path.chmod(0o700)

    def mkdir(self, name):
        path = self.projects / name
        path.mkdir(parents=True)
        return path

    def cli(self, *args, status=0, tty="", bdu="", du="", fzf="", sizes=None):
        config = dict(bdu=bdu, du=du, fzf=fzf, sizes=sizes)
        (self.base / "config").write_text(json.dumps(config))
        log = self.base / "calls"
        log.write_text("")
        master, slave = pty.openpty()
        try:
            termios.tcsetwinsize(slave, (36, 120))
            proc = subprocess.run([CLI, *args], cwd=self.base, env=self.env, timeout=20,
                                  stdin=slave if "i" in tty else subprocess.DEVNULL,
                                  stdout=slave if "o" in tty else subprocess.PIPE,
                                  stderr=subprocess.PIPE)
            out = proc.stdout
            if "o" in tty:
                os.set_blocking(master, False)
                try:
                    out = os.read(master, 65536).replace(b"\r\n", b"\n")
                except BlockingIOError:
                    out = b""
        finally:
            os.close(slave)
            os.close(master)
        self.calls = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertFalse((self.base / "unsafe").exists())
        self.assertEqual(proc.returncode, status, (args, proc.stderr, self.calls))
        if status:
            self.assertEqual(out, b"")
            self.assertTrue(proc.stderr)
            if status == 1:
                self.assertTrue(proc.stderr.startswith(b"devjunk:"))
            for value in (bytes(self.base), b"private-diagnostic", b"\x1b", b"Traceback"):
                self.assertNotIn(value, proc.stderr)
        else:
            self.assertEqual(proc.stderr, b"")
        return out.decode("ascii")

    def test_usage(self):
        for flag in ("-h", "--help"):
            self.assertIn("--list", self.cli(flag))
        for args in (("--bad",), ("extra",), ("--list", "extra"), ("--list", "--list"),
                     ("--help", "-r", "tools"), ("-r",), ("--root", "other"),
                     ("-r", "tools", "--root", "school")):
            with self.subTest(args=args):
                self.cli(*args, status=2)
                self.assertEqual(self.calls, [])

    def test_empty_and_missing_roots(self):
        self.stub("fzf", FZF)
        self.assertEqual(self.cli(tty="io"), "")
        self.assertEqual(self.calls, [])
        self.cli("-r", "school", status=1)
        self.env["DEVJUNK_SCHOOL_ROOT"] = str(self.home / "unavailable")
        self.cli(status=1)
        self.mkdir("build")
        self.assertEqual(self.cli("-r", "projects"), "17\tprojects/build\n")
        del self.env["DEVJUNK_SCHOOL_ROOT"]
        self.env["HOME"] = str(self.mkdir(self.base / "empty"))
        self.cli(status=1)

    def test_default_roots_and_selection(self):
        for name in ("projects", "school", "tools", "worktrees"):
            self.mkdir(self.home / "dev" / name / "build")
        self.mkdir(self.home / ".dotfiles/build")
        self.assertEqual(self.cli(), "".join(f"17\t{name}/build\n" for name in
                                             ("dotfiles", "projects", "school", "tools", "worktrees")))
        other = self.mkdir(self.base / "other root/dist")
        self.env.update(DEVJUNK_TOOLS_ROOT=str(other.parent), DEVJUNK_PROJECTS_ROOT="relative")
        self.assertEqual(self.cli("--root", "tools", "--list"), "17\ttools/dist\n")
        self.cli(status=1)
        self.assertEqual(self.calls, [])

    def test_overlapping_roots_and_equal_paths(self):
        self.mkdir("pkg/dist")
        self.mkdir("pkg-two/build")
        self.env.update(DEVJUNK_PROJECTS_ROOT=str(self.projects / "pkg"),
                        DEVJUNK_TOOLS_ROOT=str(self.projects / "pkg") + "/",
                        DEVJUNK_SCHOOL_ROOT=str(self.projects / "pkg-two"))
        self.assertEqual(self.cli(), "17\tprojects/dist\n17\tschool/build\n")
        self.env["DEVJUNK_WORKTREES_ROOT"] = str(self.projects)
        self.assertEqual(self.cli(), "17\tworktrees/pkg-two/build\n17\tworktrees/pkg/dist\n")
        self.assertEqual(self.cli("-r", "tools"), "17\ttools/dist\n")

    def test_unsafe_roots(self):
        link = self.base / "link"
        link.symlink_to(self.home)
        (self.home / "file").touch()
        for name in (".config", ".dotfiles", "SECRETS-old", "cache", "repo.git", "CVS"):
            self.mkdir(self.home / name / "pkg")
        for root in (self.base, self.home, self.home / "dev", self.home / "file",
                     self.home / ".config", self.home / ".dotfiles", self.home / "cache/pkg",
                     self.home / "SECRETS-old/pkg", self.home / "repo.git", self.home / "CVS",
                     link, link / "dev/projects", "home/dev/projects", f"{self.projects}/.",
                     f"{self.projects}/../projects"):
            with self.subTest(root=root):
                self.env["DEVJUNK_PROJECTS_ROOT"] = str(root)
                self.cli("-r", "projects", status=1)
                self.assertEqual(self.calls, [])
        self.env["DEVJUNK_DOTFILES_ROOT"] = str(self.home / ".dotfiles/pkg")
        self.cli("-r", "dotfiles", status=1)
        self.env["HOME"] = str(link)
        for root in (self.home, self.home / "dev"):
            self.env["DEVJUNK_PROJECTS_ROOT"] = str(root)
            self.cli("-r", "projects", status=1)

    def test_reject_broad_and_system_paths_before_traversal(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            for root in ("/", "/tmp", "/sys/audit", "/proc/audit", "/dev/audit"):
                with self.subTest(root=root), self.assertRaises(ValueError):
                    os.environ["DEVJUNK_PROJECTS_ROOT"] = root
                    devjunk_scan._root_path("projects")

    def test_global_discovery_limits(self):
        self.mkdir("build")
        self.mkdir(self.home / "dev/tools/dist")
        (self.projects / ".ignored").touch()
        with mock.patch.dict(os.environ, self.env, clear=True):
            for limit, count in (("MAX_ARTIFACTS", 2), ("MAX_ENTRIES", 3)):
                with self.subTest(limit=limit):
                    with mock.patch.object(devjunk_scan, limit, count):
                        self.assertEqual(len(devjunk_scan.discover(None)), 2)
                    with mock.patch.object(devjunk_scan, limit, count - 1):
                        with self.assertRaises(ValueError):
                            devjunk_scan.discover(None)

    def test_skip_other_filesystems(self):
        self.mkdir("mount/build")
        self.mkdir("dist")
        stat = os.stat

        def mounted_stat(path, **kwargs):
            info = stat(path, **kwargs)
            if path == b"mount":
                return mock.Mock(st_mode=info.st_mode, st_dev=info.st_dev + 1, st_ino=info.st_ino)
            return info

        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(len(devjunk_scan.discover("projects")), 2)
            with mock.patch.object(os, "stat", mounted_stat):
                artifacts = devjunk_scan.discover("projects")
            self.assertEqual([a.path for a in artifacts], [b"projects/dist"])

    def assert_permission_failure(self, path, mode):
        original = path.stat().st_mode
        path.chmod(mode)
        try:
            if os.access(path, os.R_OK | os.X_OK):
                self.skipTest("process bypasses directory permissions")
            self.cli("-r", "projects", du="real", status=1)
        finally:
            path.chmod(original)

    def test_discovery_permission_denied(self):
        self.assert_permission_failure(self.projects, 0o400)
        self.assertEqual(self.calls, [])
        self.mkdir("build")
        self.assert_permission_failure(self.mkdir("blocked"), 0)
        self.assertEqual(self.calls, [])

    def test_du_permission_denied_inside_artifact(self):
        self.assert_permission_failure(self.mkdir("build/blocked"), 0)
        self.assertEqual(self.calls, [["du", ["home/dev/projects/build"]]])

    def test_exact_names_ignores_and_pruning(self):
        (self.projects / ".gitignore").write_text("*\n")
        (self.projects / ".ignore").write_text("*\n")
        valid = ("--help/build", ".next", "build", "dist", "ignored/node_modules", "pkg/target")
        for name in valid:
            self.mkdir(name + "/child/node_modules")
        for name in (".hidden", ".git", ".config/nvim", "nvim/.config/nvim", "cache",
                     "caches", "__pycache__", "CVS", "repo.git", "vendor", "venv",
                     "secrets", "tokens.json", "Credentials.d", "private_key", "server.pem"):
            self.mkdir(name + "/build")
        for name in ("targeted", "dist-old", "node_modules2", "BUILD", "next"):
            self.mkdir(name)
        (self.projects / "target").touch()
        outside = self.mkdir(self.base / "outside/build")
        (self.projects / "link").symlink_to(outside.parent)
        (self.projects / "node_modules").symlink_to(outside)
        self.assertEqual(self.cli(), "".join(f"17\tprojects/{name}\n" for name in valid))
        self.env["DEVJUNK_PROJECTS_ROOT"] = str(self.projects / "build")
        self.assertEqual(self.cli(), "17\tprojects/child/node_modules\n")

    def test_dotfiles_stow_boundaries(self):
        root = self.home / ".dotfiles"
        valid = (".config/nvim/build", "docs/dist", "terminal/.config/kitty/.next")
        for path in (*valid, ".config/other/build", ".config/nvim/.hidden/build",
                     "one/two/.config/fish/dist", ".config/build", ".config/.next",
                     ".config/tmux/passwords/dist", ".pkg/.config/hypr/build"):
            self.mkdir(root / path)
        (root / ".config/fish").symlink_to(root / ".config/nvim")
        self.assertEqual(self.cli(), "".join(f"17\tdotfiles/{name}\n" for name in valid))

    def test_depth_limit_no_partial_results(self):
        self.mkdir("build")
        self.mkdir("a/" * 31 + "target")
        self.assertEqual(len(self.cli().splitlines()), 2)
        self.mkdir("a/" * 32 + "dist")
        self.stub("fzf", FZF)
        self.cli(tty="io", status=1)
        self.assertEqual(self.calls, [])

    def test_byte_escaping_and_raw_sort_order(self):
        self.mkdir(os.fsdecode(b"z\\\t\n\r\x1b\x7f\xff" + "Ω".encode()) + "/build")
        self.mkdir("a\n/dist")
        self.mkdir("a !'$(>unsafe)/target")
        self.mkdir("zzz/.next")
        self.assertEqual(self.cli("--list", sizes=[10, 10, 2, 100]),
                         "100\tprojects/zzz/.next\n"
                         "10\tprojects/a\\n/dist\n"
                         "10\tprojects/a !'$(>unsafe)/target\n"
                         "2\tprojects/z\\\\\\t\\n\\r\\x1b\\x7f\\xff\\xce\\xa9/build\n")

    def test_real_allocated_usage_and_hardlinks(self):
        first = self.mkdir("a/build")
        second = self.mkdir("b/dist")
        data = first / ".hidden"
        data.write_bytes(b"x" * 65536)
        os.link(data, second / "shared")
        (first / "nested").symlink_to(self.mkdir(self.base / "outside"))
        (self.base / "outside/file").write_bytes(b"y" * 131072)
        self.env["PATH"] = str(self.mkdir(self.base / "real"))
        (self.base / "real/du").symlink_to("/usr/bin/du")
        output = subprocess.run(["/usr/bin/du", "-skPx", "--", first, second],
                                env=self.env, cwd=self.base, check=True, capture_output=True).stdout
        sizes = [int(line.split(b"\t")[0]) for line in output.splitlines()]
        expected = f"{sizes[0]}\tprojects/a/build\n{sizes[1]}\tprojects/b/dist\n"
        self.assertEqual(self.cli(), expected)
        bdu = shutil.which("bdu")
        if bdu and os.path.isabs(bdu):
            version = subprocess.run([bdu, "--version"], env=self.env, cwd=self.base,
                                     capture_output=True, timeout=5)
            if not version.returncode and version.stdout == b"bdu 0.1.1\n" and not version.stderr:
                self.env["PATH"] = str(self.mkdir(self.base / "fast"))
                (self.base / "fast/bdu").symlink_to(bdu)
                self.assertEqual(self.cli(), expected)

    def test_reject_swapped_artifact_before_sizing(self):
        self.mkdir("build")
        self.stub("bdu", SCANNER)
        for mode in ("swap-dir", "swap-link"):
            with self.subTest(mode=mode):
                self.cli(bdu=mode, status=1)
                self.assertEqual(self.calls, [["bdu", ["--version"]]])

    def test_audit_deadline_does_not_fall_back(self):
        self.mkdir("build")
        self.stub("bdu", SCANNER)
        self.cli(bdu="alarm", status=1)
        self.assertEqual(self.calls, [["bdu", ["--version"]], ["bdu", ["home/dev/projects/build"]]])

    def test_scanner_protocol_and_fallback(self):
        self.mkdir("b/build")
        self.mkdir("a/dist")
        paths = ["home/dev/projects/a/dist", "home/dev/projects/b/build"]
        fallback = "17\tprojects/a/dist\n17\tprojects/b/build\n"
        self.assertEqual(self.cli(), fallback)
        self.assertEqual(self.calls, [["du", paths]])
        self.stub("bdu", SCANNER)
        probe = ["bdu", ["--version"]]
        self.assertEqual(self.cli(), "23\tprojects/a/dist\n23\tprojects/b/build\n")
        self.assertEqual(self.calls, [probe, ["bdu", paths]])
        for mode in ("version", "version-noise", "version-truncated"):
            with self.subTest(mode=mode):
                self.assertEqual(self.cli(bdu=mode), fallback)
                self.assertEqual(self.calls, [probe, ["du", paths]])
        for mode in ("error", "noise", "partial", "extra", "reverse", "truncated", "operand",
                     "overlong", "1.5", "-1", "123456789012345678"):
            with self.subTest(mode=mode):
                self.assertEqual(self.cli(bdu=mode), fallback)
                self.assertEqual(self.calls, [probe, ["bdu", paths], ["du", paths]])
                self.cli(bdu=mode, du=mode, status=1)

    def test_batch_failure_disables_bdu_and_never_prints_partial_totals(self):
        self.stub("bdu", SCANNER)
        self.stub("fzf", FZF)
        names = [f"{i:02}/build" for i in range(65)]
        for name in reversed(names):
            self.mkdir(name)
        paths = ["home/dev/projects/" + name for name in names]
        self.assertEqual(self.cli(bdu="noise"), "".join(f"17\tprojects/{n}\n" for n in names))
        self.assertEqual(self.calls, [["bdu", ["--version"]], ["bdu", paths[:64]],
                                      ["du", paths[:64]], ["du", paths[64:]]])
        for tty in ("", "io"):
            self.cli(tty=tty, bdu="last", du="error", status=1)
            self.assertEqual(self.calls, [["bdu", ["--version"]], ["bdu", paths[:64]],
                                          ["bdu", paths[64:]], ["du", paths[64:]]])

    def test_list_no_picker(self):
        self.mkdir("pkg/dist")
        for tty in ("", "i", "o", "io"):
            args = ["--list"] if tty == "io" else []
            self.assertEqual(self.cli(*args, tty=tty), "17\tprojects/pkg/dist\n")
        self.cli(tty="io", status=1)

    def test_picker_alignment_total_selection_and_environment(self):
        self.stub("bdu", SCANNER)
        self.stub("fzf", FZF)
        startup = self.base / "startup"
        startup.write_text(": >unsafe\n")
        for name in ("bdu", "du", "fzf"):
            path = self.base / name
            path.write_text("#!/bin/bash\n: >unsafe\n")
            path.chmod(0o700)
        self.env.update(PATH=".::bin:" + str(self.bin), ENV=str(startup), BASH_ENV=str(startup),
                        SHELLOPTS="xtrace", BASHOPTS="extglob", CDPATH=".", FZF_OTHER="hostile",
                        FZF_DEFAULT_COMMAND=": >unsafe", FZF_DEFAULT_OPTS_FILE=str(startup),
                        FZF_DEFAULT_OPTS="--bind=start:execute(: >unsafe)")
        self.env["BASH_FUNC_fzf%%"] = "() { : >unsafe; }"
        for name in ("a", "b", "c", "d", "z $(>unsafe)\n"):
            self.mkdir(name + "/build")
        selected = self.cli(tty="io", sizes=[63619, 63620, 772, 1048576, 0])
        self.assertEqual(selected, "projects/z $(>unsafe)\\n/build\n")
        self.assertEqual([tool for tool, args in self.calls], ["bdu", "bdu", "fzf"])
        options = self.calls[-1][1]
        for flag in ("--height=40%", "--border=rounded", "--no-sort"):
            self.assertIn(flag, options)
        text = " ".join(options)
        for phrase in ("Generated artifacts   1.1 GiB", "Enter", "print", "Esc", "quit"):
            self.assertIn(phrase, text)
        self.assertNotRegex(text, "preview|execute|reload|become")
        rows = (self.base / "rows").read_text().splitlines()
        expected = [(1, "GiB", "d"), (62.1, "MiB", "b"), (62.1, "MiB", "a"),
                    (772, "KiB", "c"), (0, "B", "z $(>unsafe)\\n")]
        columns = set()
        for row, (size, unit, name) in zip(rows, expected, strict=True):
            match = re.fullmatch(r" *(\d+(?:\.\d)?) ([GMK]iB|B) {2,}(projects/.*)", row)
            self.assertIsNotNone(match, row)
            self.assertEqual(float(match[1]), size)
            self.assertEqual(match.groups()[1:], (unit, f"projects/{name}/build"))
            columns.add((match.start(2), match.start(3)))
        self.assertEqual(len(columns), 1)

    def test_picker_cancel_and_reject_forged_rows(self):
        self.stub("fzf", FZF)
        self.mkdir("pkg/build")
        self.assertEqual(self.cli(tty="io", fzf="cancel"), "")
        for mode in ("forge", "size", "double", "truncated", "empty", "error"):
            with self.subTest(mode=mode):
                self.cli(tty="io", fzf=mode, status=1)


if __name__ == "__main__":
    unittest.main()
