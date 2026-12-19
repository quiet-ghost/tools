#!/usr/bin/python3 -I
"""Exercise devsize on private fixtures with scripted picker selections."""

import json
import os
from pathlib import Path
import pty
import shutil
import subprocess
import sys
import tempfile
import termios
import unittest
from unittest import mock


CLI = Path(__file__).resolve().parents[1] / "bin/devsize"
sys.dont_write_bytecode = True
sys.path.insert(0, str(CLI.parents[1] / "lib"))
import devsize_scan


STUB = r"""#!/usr/bin/python3 -I
import json, os, re, sys
from pathlib import Path
base = Path(__file__).parent.parent
tool = Path(__file__).name
args = sys.argv[1:]
config = base / "config"
mode, steps = json.loads(config.read_text())
if (any(k.startswith(("FZF_", "BASH_FUNC_")) or k in
        ("BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS", "CDPATH") for k in os.environ)
        or not all(map(os.path.isabs, os.get_exec_path()))):
    (base / "unsafe").touch()

def record(*data):
    with (base / "calls").open("a") as log:
        print(json.dumps([tool, *data]), file=log)
"""

SCANNER = r"""
if tool == "bdu" and args == ["--version"]:
    record(args)
    print("bdu 0.1.1")
    sys.exit()
flags = ["--no-tui", "-sk", "-x", "-l", "--"] if tool == "bdu" else ["-skPx", "-l", "--"]
paths = args[len(flags):]
if (args[:len(flags)] != flags or not 1 <= len(paths) <= 64
        or not all(re.fullmatch(r"/proc/self/fd/[0-9]+/\.", p)
                   and os.path.isdir(p) for p in paths)):
    (base / "unsafe").touch()
    sys.exit(2)
record([Path(os.readlink(p[:-2])).name for p in paths])
if mode == "fallback" and tool == "bdu":
    print("private-diagnostic", file=sys.stderr)
if mode == "alarm" and len(paths) == 1:
    os.execv("/bin/bash", ["bash", "-p", "-c", 'kill -ALRM "$PPID"'])
if mode == "partial" and len(paths) == 1:
    sys.exit()
sizes = [23 if tool == "bdu" else 17] * len(paths)
if mode == "malformed" and tool == "bdu":
    sizes[-1] = "invalid"
if mode == "units":
    sizes = [63619, 63620, 772, 1048576]
for size, path in zip(sizes, paths, strict=True):
    print(size, path, sep="\t")
"""

FZF = r"""
rows = sys.stdin.buffer.read().decode("ascii").splitlines(keepends=True)
record(args, rows)
step = steps.pop(0)
config.write_text(json.dumps([mode, steps]))
if step == "cancel":
    sys.exit(130)
if step == "swap":
    folder = Path.cwd() / "child"
    folder.rename(base / "original")
    folder.mkdir()
    step = 0
if step == "forge":
    sys.stdout.write("    17 KiB  D invented/\n")
else:
    sys.stdout.write(rows[step])
"""


class Devsize(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="devsize-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "home"
        self.root = self.home / "dev/project"
        self.root.mkdir(parents=True)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.env = dict(HOME=str(self.home), PATH=str(self.bin), TMPDIR=str(self.base),
                        TERM="xterm-256color", LC_ALL="C.UTF-8", SHELL="/bin/bash",
                        WT_ROOT=str(self.base / "missing"))

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(STUB + body)
        path.chmod(0o700)

    def cli(self, *args, tty="", size=(36, 120), steps=(), mode="", status=0):
        (self.base / "config").write_text(json.dumps([mode, steps]))
        log = self.base / "calls"
        log.write_text("")
        master, slave = pty.openpty()
        try:
            termios.tcsetwinsize(slave, size)
            proc = subprocess.run([CLI, *args], cwd=self.root, env=self.env, timeout=20,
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
        self.assertFalse((self.root / "unsafe").exists())
        self.assertEqual(proc.returncode, status, (args, proc.stderr, self.calls))
        if status:
            self.assertEqual(out, b"")
            self.assertTrue(proc.stderr)
            if status == 1:
                self.assertTrue(proc.stderr.startswith(b"devsize:"))
            for value in (bytes(self.base), b"private-diagnostic", b"\x1b", b"Traceback"):
                self.assertNotIn(value, proc.stderr)
        else:
            self.assertEqual(proc.stderr, b"")
        return out.decode("ascii")

    def test_arguments_and_literal_directory(self):
        for flag in ("-h", "--help"):
            self.assertIn("--list", self.cli(flag))
        for args in (("",), ("--",), ("--", ""), ("--bad",), ("--list", "--list"),
                     ("--help", "."), (".", "."), ("--", ".", "."), ("--list", "--")):
            with self.subTest(args=args):
                self.cli(*args, status=2)
        literal = self.root / "--help"
        literal.mkdir()
        (literal / "child").touch()
        self.assertEqual(self.cli("--list", "--", "--help"), "0\tchild\n")
        self.assertEqual(self.cli("--", str(literal)), "0\tchild\n")

    def test_empty_cwd_and_noninteractive_streams(self):
        self.stub("fzf", FZF)
        self.assertEqual(self.cli(tty="io"), "")
        self.assertEqual(self.calls, [])
        (self.root / "file").touch()
        for tty in ("", "i", "o", "io"):
            args = ["--list"] if tty == "io" else []
            self.assertEqual(self.cli(*args, tty=tty), "0\tfile\n")
            self.assertEqual(self.calls, [])

    def test_raw_order_escaping_and_direct_filters(self):
        self.stub("du", SCANNER)
        (self.root / ".gitignore").write_text("*\n")
        for name in (".hidden", "server.pem", "Credentials.d", "a\n", "a !'$(>unsafe)",
                     os.fsdecode(b"z\\\t\r\x1b\x7f\xff" + "Ω".encode())):
            (self.root / name).touch()
        for name in ("cache", "node_modules", ".git", "SECRETS-old"):
            (self.root / name).mkdir()
        (self.root / "link").symlink_to(self.root / "cache")
        (self.root / "alias").symlink_to(self.root / "a\n")
        os.mkfifo(self.root / "pipe")
        expected = ("17\tcache/\n17\tnode_modules/\n0\ta\\n\n0\ta !'$(>unsafe)\n"
                    "0\tz\\\\\\t\\r\\x1b\\x7f\\xff\\xce\\xa9\n")
        for path in (".", "./", str(self.root)):
            self.assertEqual(self.cli(path), expected)
            self.assertEqual(self.calls, [["du", ["cache", "node_modules"]]])

    def test_broad_and_system_paths_before_traversal(self):
        # Keep the HOME ancestor check from masking the /tmp/opencode rule.
        with mock.patch.dict(os.environ, {"HOME": "/devsize-fixture/home"}, clear=True):
            for path in ("/", "/tmp", "/tmp/opencode", "/home/someone", "/opt",
                         "/bin/x", "/boot/x", "/dev/x", "/etc/x", "/lib/x", "/lib64/x",
                         "/proc/x", "/root/x", "/run/x", "/sbin/x", "/sys/x", "/usr/x", "/var/x"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    devsize_scan.root_path(path)

    def test_unsafe_fixture_roots(self):
        self.stub("du", SCANNER)
        (self.root / "file").touch()
        for name in (".hidden", "Secrets-old"):
            (self.root / name / "child").mkdir(parents=True)
        link = self.base / "alias"
        link.symlink_to(self.home)
        direct = self.base / "direct"
        direct.symlink_to(self.root)
        for path in (self.base, self.home, self.home / "dev", "file", "missing", "../project",
                     ".hidden/child", "Secrets-old/child", direct, link, link / "dev/project"):
            with self.subTest(path=path):
                self.cli(path, status=1)
                self.assertEqual(self.calls, [])
        self.env["HOME"] = str(link)
        for path in (self.home, self.home / "dev"):
            self.cli(path, status=1)
            self.assertEqual(self.calls, [])
        self.assertEqual(self.cli(self.root), "0\tfile\n")

        other_home = self.base / "other"
        other_home.mkdir()
        target = self.base / "workspace"
        (target / "project").mkdir(parents=True)
        (other_home / "dev").symlink_to(target)
        self.env["HOME"] = str(other_home)
        self.cli(target, status=1)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.cli(target / "project"), "")

    def test_skipped_names_count_toward_limit_and_device_boundary(self):
        (self.root / ".hidden").touch()
        (self.root / "mount").mkdir()
        (self.root / "file").touch()
        stat = os.stat

        def mounted_stat(path, **kwargs):
            info = stat(path, **kwargs)
            if path == b"mount":
                return mock.Mock(st_mode=info.st_mode, st_dev=info.st_dev + 1, st_ino=info.st_ino)
            return info

        with mock.patch.dict(os.environ, self.env, clear=True), \
                devsize_scan.open_root(str(self.root)) as root, mock.patch.object(os, "stat", mounted_stat):
            with mock.patch.object(devsize_scan, "MAX_ENTRIES", 3):
                self.assertEqual([r.name for r in devsize_scan.scan(root, [])], [b"file"])
            with mock.patch.object(devsize_scan, "MAX_ENTRIES", 2), self.assertRaises(ValueError):
                devsize_scan.scan(root, [])

    def test_allocated_blocks_hardlinks_and_real_scanner_parity(self):
        data = self.root / "data"
        data.write_bytes(b"x" * 65536)
        os.link(data, self.root / "copy")
        sparse = self.root / "sparse"
        sparse.touch()
        os.truncate(sparse, 1 << 30)
        outside = self.base / "outside"
        outside.write_bytes(b"y" * 131072)
        sizes = {name: ((self.root / name).stat().st_blocks + 1) // 2
                 for name in ("data", "copy", "sparse")}
        for name in ("a", "b"):
            folder = self.root / name
            folder.mkdir()
            os.link(data, folder / ".hidden")
            os.link(data, folder / "tokens.json")
            (folder / ".gitignore").write_text("*\n")
            (folder / "ignored").write_bytes(b"z" * 32768)
            (folder / "link").symlink_to(outside)
            blocks = folder.stat().st_blocks + sum(p.lstat().st_blocks for p in folder.iterdir())
            sizes[name + "/"] = (blocks + 1) // 2
        expected = "".join(f"{sizes[n]}\t{n}\n" for n in sorted(sizes, key=lambda n: (-sizes[n], n)))
        (self.bin / "du").symlink_to("/usr/bin/du")
        self.assertEqual(self.cli(), expected)
        bdu = shutil.which("bdu")
        if bdu and os.path.isabs(bdu):
            version = subprocess.run([bdu, "--version"], env=self.env, cwd=self.base,
                                     capture_output=True, timeout=5)
            if not version.returncode and version.stdout == b"bdu 0.1.1\n" and not version.stderr:
                fast = self.base / "fast"
                fast.mkdir()
                (fast / "bdu").symlink_to(bdu)
                self.env["PATH"] = str(fast)
                self.assertEqual(self.cli(), expected)

    def test_batches_fallback_and_no_partial_output(self):
        self.stub("bdu", SCANNER)
        self.stub("du", SCANNER)
        names = [f"d{i:02}" for i in range(65)]
        for name in reversed(names):
            (self.root / name).mkdir()
        (self.root / "file").touch()
        expected = "".join(f"17\t{name}/\n" for name in names) + "0\tfile\n"
        probe = ["bdu", ["--version"]]
        for mode in ("fallback", "malformed"):
            self.assertEqual(self.cli(mode=mode), expected)
            self.assertEqual(self.calls, [probe, ["bdu", names[:64]], ["du", names[:64]],
                                          ["du", names[64:]]])
        self.cli(mode="partial", status=1)
        self.assertEqual(self.calls, [probe, ["bdu", names[:64]], ["bdu", names[64:]],
                                      ["du", names[64:]]])
        self.cli(mode="alarm", status=1)
        self.assertEqual(self.calls, [probe, ["bdu", names[:64]], ["bdu", names[64:]]])

    def test_picker_rounds_units_but_sorts_by_exact_kib(self):
        self.stub("du", SCANNER)
        self.stub("fzf", FZF)
        for name in ("a", "b", "c", "d"):
            (self.root / name).mkdir()
        self.assertEqual(self.cli("--list", mode="units"),
                         "1048576\td/\n63620\tb/\n63619\ta/\n772\tc/\n")
        self.assertEqual(self.cli(tty="io", mode="units", steps=["cancel"]), "")
        self.assertEqual(self.calls[-1][2], [
            "   1.0 GiB  D d/\n",
            "  62.1 MiB  D b/\n",
            "  62.1 MiB  D a/\n",
            "   772 KiB  D c/\n",
        ])

    def test_picker_file_directory_back_and_hostile_environment(self):
        self.stub("du", SCANNER)
        self.stub("fzf", FZF)
        self.stub("editor", '(base / "unsafe").touch()')
        startup = self.base / "startup"
        startup.write_text(": >unsafe\n")
        self.env.update(PATH=".::bin:" + str(self.bin), ENV=str(startup), BASH_ENV=str(startup),
                        EDITOR="editor", VISUAL="editor", SHELLOPTS="xtrace", BASHOPTS="extglob",
                        CDPATH=".", FZF_OTHER="hostile", FZF_DEFAULT_COMMAND=": >unsafe",
                        FZF_DEFAULT_OPTS_FILE=str(startup), FZF_DEFAULT_OPTS="--bind=start:execute(: >unsafe)")
        self.env["BASH_FUNC_fzf%%"] = "() { : >unsafe; }"
        (self.root / "child\n").mkdir()
        (self.root / "file $(>unsafe)").touch()
        self.assertEqual(self.cli(tty="io", steps=[1, 0, 0, "cancel"]), "")
        self.assertEqual([c[0] for c in self.calls], ["du", "fzf", "fzf", "fzf", "du", "fzf"])
        _, options, rows = self.calls[1]
        for flag in ("--height=40%", "--border=rounded", "--no-sort", "--bind=enter:accept-non-empty"):
            self.assertIn(flag, options)
        self.assertNotRegex(" ".join(options), "execute|reload|become|preview")
        self.assertEqual(len(rows), 2)
        self.assertRegex(rows[0], r"^ *17 KiB +D +child\\n/\n$")
        self.assertRegex(rows[1], r"^ *0 B +F +file \$\(>unsafe\)\n$")
        self.assertEqual(rows[0].index("D"), rows[1].index("F"))
        self.assertEqual(self.calls[2], self.calls[1])
        self.assertEqual(self.calls[-1], self.calls[1])
        _, child_options, child_rows = self.calls[3]
        self.assertEqual(len(child_rows), 1)
        self.assertIn("..", child_rows[0])
        self.assertIn("child\\n/ ", " ".join(child_options))

    def test_picker_compact_cancel_forgery_and_directory_swap(self):
        self.stub("du", SCANNER)
        (self.root / "child").mkdir()
        self.cli(tty="io", status=1)
        self.stub("fzf", FZF)
        long_name = "wide-" * 12 + "tail"
        (self.root / long_name).mkdir()
        (self.root / long_name / "file").touch()
        for size in ((10, 80), (24, 38)):
            self.assertEqual(self.cli(long_name, tty="io", size=size, steps=["cancel"]), "")
            options = self.calls[-1][1]
            prompt = next(arg[9:] for arg in options if arg.startswith("--prompt="))
            self.assertTrue(prompt.endswith("tail/ "))
            self.assertLess(len(prompt), size[1])
            for flag in ("--height=100%", "--border=none", "--padding=0", "--no-info"):
                self.assertIn(flag, options)
        for step in ("forge", "swap"):
            self.cli(tty="io", steps=[step, "cancel"], status=1)
            self.assertEqual([c[0] for c in self.calls], ["du", "fzf"])


if __name__ == "__main__":
    unittest.main()
