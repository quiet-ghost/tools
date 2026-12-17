#!/usr/bin/python3 -I
"""Exercise jsonview with synthetic input, a controlling tty and only private tools."""

import fcntl
import json
import os
from pathlib import Path
import pty
import struct
import subprocess
import sys
import tempfile
import termios
import unittest


sys.dont_write_bytecode = True
CLI = Path(__file__).resolve().parents[1] / "bin/jsonview"

STUB = r"""#!/usr/bin/python3 -I
import json, os, subprocess, sys
from pathlib import Path
sys.dont_write_bytecode = True
tool = Path(__file__)
base = tool.parent.parent
args = sys.argv[1:]
data = sys.stdin.buffer.read()
with (base / "calls").open("a") as log:
    print(tool.name, file=log)
if (b"HIDDEN" in data or any(k.startswith(("FZF_", "BAT_")) or k in ("BASH_ENV", "ENV")
                            for k in os.environ)
        or any(word in repr((args, dict(os.environ))) for word in ("HIDDEN", "PAYLOAD", ">unsafe"))):
    (base / "unsafe").touch()
"""

FZF = r"""
rows = data.splitlines(keepends=True)
for i, row in enumerate(rows):
    assert row.startswith(f"{i}\t\0\t".encode()) and row.count(b"\0") == 1 and row.endswith(b"\n")
with (base / "screens").open("a") as log:
    print(json.dumps([args, data.decode()]), file=log)
steps = (base / "steps").read_text().splitlines()
key, index, *action = steps.pop(0).split()
(base / "steps").write_text("\n".join(steps))
if index == "none":
    print(key)
    sys.exit(0 if action == ["success"] else 1)
assert index.isdecimal() and int(index) > 0
row = rows[int(index)]
if action == ["preview"]:
    command = next(a.split("=", 1)[1] for a in args if a.startswith("--preview="))
    assert "{1}" in command and "{}" not in command and not (base / "unsafe").exists()
    for path in os.environ.values():
        if path.startswith("/proc/") and "/fd/" in path:
            assert os.readlink(path).startswith("/memfd:") and b"HIDDEN" not in Path(path).read_bytes()
    os.environ.update(FZF_CURRENT_ITEM="PAYLOAD", FZF_QUERY="PAYLOAD", FZF_PREVIEW_LINES="24")
    result = subprocess.run(["/bin/bash", "-p", "-c", command.replace("{1}", index)],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    (base / "preview").write_bytes(result.stdout + result.stderr)
if action == ["shrink"]:
    import fcntl, struct, termios
    with open("/dev/tty", "wb") as tty:
        fcntl.ioctl(tty, termios.TIOCSWINSZ, struct.pack("HHHH", 10, 40, 0, 0))
if key == "cancel":
    sys.exit(130)
if key == "forge":
    key, row = "ctrl-y", index.encode() + b"\t\0\t$(>unsafe)\n"
sys.stdout.buffer.write((b"" if key == "enter" else key.encode()) + b"\n" + row)
if action == ["fail"]:
    sys.exit(1)
"""

CLIPBOARD = r"""
assert args == ["--type", "text/plain"]
(base / "copied").write_bytes(data)
"""

FORMATTER = r"""
assert args == ["-M", "."]
sys.stdout.buffer.write(data.replace(b",", b",\n  ") + b"\n")
"""


def controlling_tty():
    fcntl.ioctl(1, termios.TIOCSCTTY, 0)


class Jsonview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="jsonview-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.stub("fzf", FZF)
        self.stub("wl-copy", CLIPBOARD)
        self.env = dict(HOME=tmp.name, TMPDIR=tmp.name, PATH=str(self.bin),
                        LC_ALL="C.UTF-8", TERM="xterm-256color")

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(STUB + body + "\n")
        path.chmod(0o700)

    def cli(self, *args, data=b"null", status=0, tty="", steps="cancel 1", size=(36, 120),
            copied=None, stdout=subprocess.PIPE):
        for name in ("calls", "screens", "preview", "copied"):
            (self.base / name).unlink(missing_ok=True)
        (self.base / "steps").write_text(steps)
        master, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", *size, 0, 0))
            proc = subprocess.run([CLI, *args], cwd=self.base, env=self.env, timeout=15,
                                  start_new_session=True,
                                  preexec_fn=controlling_tty if tty == "interactive" else None,
                                  stdin=slave if data is None else None, input=data,
                                  stdout=slave if tty else stdout, stderr=subprocess.PIPE)
            out = proc.stdout or b""
            if tty:
                os.set_blocking(master, False)
                try:
                    out = os.read(master, 65536).replace(b"\r\n", b"\n")
                except BlockingIOError:
                    out = b""
        finally:
            os.close(slave)
            os.close(master)
        self.assertFalse((self.base / "unsafe").exists())
        self.assertEqual(proc.returncode, status, proc.stderr)
        if status:
            self.assertEqual(out, b"")
            self.assertTrue(proc.stderr)
        else:
            self.assertEqual(proc.stderr, b"")
        for marker in (b"HIDDEN", b"private-diagnostic", b"Traceback", bytes(self.base), b"\x1b"):
            self.assertNotIn(marker, proc.stderr + out)
        clip = self.base / "copied"
        self.assertEqual(clip.read_bytes() if clip.exists() else None, copied)
        if tty != "interactive" or "--list" in args:
            self.assertFalse((self.base / "calls").exists())
        return out.decode()

    def pick(self, data, steps, **kwargs):
        self.cli(data=data, tty="interactive", steps=steps, **kwargs)
        self.assertEqual((self.base / "steps").read_text(), "")
        return [json.loads(line) for line in (self.base / "screens").read_text().splitlines()]

    def preview(self, data, calls):
        self.pick(data, "cancel 1 preview")
        self.assertEqual((self.base / "calls").read_text().splitlines(), ["fzf", *calls])
        text = (self.base / "preview").read_text()
        self.assertNotIn("HIDDEN", text)
        self.assertNotIn("private-diagnostic", text)
        return text

    def test_list_modes(self):
        (self.base / "-file").write_bytes(b"true")
        self.assertEqual(self.cli("--", "-file"), "$\ttrue\n")
        self.assertEqual(self.cli("-", tty="detached"), "$\tnull\n")
        self.assertEqual(self.cli("--list", tty="interactive"), "$\tnull\n")
        (self.bin / "fzf").unlink()
        self.cli(tty="interactive", status=1)
        self.assertEqual(self.cli("--list"), "$\tnull\n")

    def test_usage_and_bad_input(self):
        self.cli(data=None, tty="interactive", status=2)
        for args in (("--bad",), ("one", "two")):
            self.cli(*args, status=2)
        fifo = self.base / "fifo"
        os.mkfifo(fifo)
        for path in (self.base / "HIDDEN", self.base, fifo):
            self.cli(path, status=1)
        with open("/dev/full", "wb") as full:
            self.cli(stdout=full, status=1)
        for data in (b"", b" \n", b'"HIDDEN" {}', b'{"HIDDEN":1,"HIDDEN":2}', b'"\xff"',
                     br'"\ud800"', b"NaN", b"Infinity", b"-Infinity", b"01", b'"a\nb"',
                     b'{"https://user:HIDDEN@example.invalid":1}', b'{"Basic dXNlcjpwYXNz":1}',
                     b'{"Bearer HIDDEN":1}'):
            with self.subTest(data=data):
                self.cli(data=data, status=1)

    def test_document_and_list_limits(self):
        full = b"0".ljust(1024 * 1024)
        self.assertEqual(self.cli(data=full), "$\t0\n")
        self.cli(data=full + b" ", status=1)
        nested = b"[" * 64 + b"0" + b"]" * 64
        self.assertEqual(len(self.cli(data=nested).splitlines()), 65)
        self.cli(data=b"[" + nested + b"]", status=1)
        many = b"[" + b"0," * 49998 + b"0]"
        rows = self.cli(data=many).splitlines()
        self.assertEqual(len(rows), 201)
        self.assertEqual(rows[-1], "... (truncated)")
        self.cli(data=many[:-1] + b",0]", status=1)
        long = "λ" * 170
        row = self.cli(data=json.dumps({long: long}).encode()).splitlines()[1]
        for field in row.split("\t"):
            self.assertLessEqual(len(field), 160)
            self.assertTrue(field.endswith("..."))

    def test_paths_and_number_spelling(self):
        data = b'{"0":[{"a.b":-0},1.00e+90,9007199254740993,"1",{},[]]}'
        self.assertEqual(self.cli(data=data),
                         '$\tobject (1)\n$["0"]\tarray (6)\n$["0"][0]\tobject (1)\n'
                         '$["0"][0]["a.b"]\t-0\n$["0"][1]\t1.00e+90\n'
                         '$["0"][2]\t9007199254740993\n$["0"][3]\t"1"\n'
                         '$["0"][4]\t{}\n$["0"][5]\t[]\n')

    def test_escape_keys_and_values(self):
        text = '雪"\\\t\n\x1b\x7f\x85\u202e\u2028'
        rows = self.cli(data=json.dumps({text: text}).encode()).splitlines()
        self.assertEqual(len(rows), 2)
        path, value = rows[1].split("\t")
        for field in (path[2:-1], value):
            self.assertIn("雪", field)
            self.assertTrue(field.isprintable())
            self.assertEqual(json.loads(field), text)

    def test_redact_before_listing_preview_and_copy(self):
        keys = ("PaSsWoRd", "passwd", "passphrase", "pwd", "auth", "Authorization", "cookie",
                "session", "accessKey", "api_key", "PRIVATE-KEY", "credentials", "secret", "token",
                "auth_origin")
        parent = {key: {"HIDDEN": [1]} for key in keys}
        credentials = ["Bearer HIDDEN123456", "Basic SElaREVOLU9OTFk6VEVTVA==", "password=HIDDEN",
                       "https://user:HIDDEN@example.invalid", "ASIAHIDDEN0123456789"]
        parent["notes"] = [*credentials, "visible"]
        visible = {"basic info": {"asia_pacific_region": "visible"}, "basic json": {},
                   "basic id": 1, "basic zone": "visible"}
        parent.update(visible)
        data = json.dumps({"parent": parent}).encode()
        expected = dict.fromkeys(keys, "[REDACTED]")
        expected["notes"] = ["[REDACTED]"] * len(credentials) + ["visible"]
        expected.update(visible)
        self.assertEqual(self.cli(data=data).count('"[REDACTED]"'), len(keys) + len(credentials))
        self.stub("bjq", FORMATTER)
        self.stub("bat", "sys.stdout.buffer.write(data)")
        copied = json.dumps(expected, separators=(",", ":")).encode()
        self.pick(data, "ctrl-y 2 preview", copied=copied)
        self.assertEqual(json.loads((self.base / "preview").read_bytes()), expected)
        self.pick(data, "enter 2\nctrl-y 2", copied=b'"[REDACTED]"')

    def test_navigation_and_cancel(self):
        screens = self.pick(b'{"a.b":[true],"other":0}',
                            "enter 2\nenter 2\nctrl-b 1\nctrl-b 1\ncancel 1")
        options, root = screens[0]
        self.assertIn("--header-lines=1", options)
        self.assertIn("--with-nth=3..", options)
        self.assertIn("--expect=ctrl-b,ctrl-y,ctrl-p", options)
        self.assertEqual([r.split("\t")[0] for r in root.splitlines()], ["0", "1", "2", "3"])
        self.assertIn("a.b", screens[1][1].splitlines()[0])
        self.assertIn("true", screens[2][1])
        self.assertEqual(len(screens[2][1].splitlines()), 2)
        self.assertEqual(screens[3][1], screens[1][1])
        self.assertEqual(screens[4][1], root)
        first, second = self.pick(b"{}", "enter 1\nctrl-b 1")
        self.assertEqual(first, second)

    def test_no_matches(self):
        screens = self.pick(b"[0]", "enter 2\nctrl-y none\nctrl-p none\nctrl-b none\nctrl-b none")
        self.assertEqual(screens[1:4], [screens[1]] * 3)
        self.assertEqual(screens[4], screens[0])
        self.assertEqual((self.base / "calls").read_text().splitlines(), ["fzf"] * 5)
        for step in ("ctrl-y none success", "ctrl-b 1 fail", "unknown none"):
            self.pick(b"[]", step, status=1)

    def test_small_terminal(self):
        before, after = self.pick(b"[0]", "enter 2 shrink\ncancel 1", size=(20, 64))
        self.assertTrue(any(arg.startswith("--preview=") for arg in before[0]))
        self.assertFalse(any(arg.startswith("--preview=") for arg in after[0]))
        for size in ((11, 80), (12, 80), (20, 63), (19, 100)):
            options, _ = self.pick(b"[]", "cancel 1", size=size)[0]
            self.assertFalse(any(arg.startswith("--preview=") for arg in options))
            for arg in ("--height=100%", "--border=none", "--padding=0"):
                self.assertEqual(arg in options, size[0] < 12)

    def test_hostile_environment_and_forged_record(self):
        startup = self.base / "startup"
        startup.write_text(": >unsafe\n")
        self.env.update(BASH_ENV=str(startup), ENV=str(startup), SHELL=str(startup),
                        FZF_DEFAULT_COMMAND=": >unsafe", FZF_DEFAULT_OPTS_FILE=str(startup),
                        FZF_DEFAULT_OPTS="--bind=start:execute(: >unsafe)", BAT_PAGER=": >unsafe")
        text = "PAYLOAD ' $(>unsafe) `>unsafe` \t\n"
        data = json.dumps({text: text}).encode()
        self.pick(data, "enter 2\ncancel 1 preview")
        self.assertEqual(json.loads((self.base / "preview").read_bytes()), text)
        self.pick(data, "forge 2", status=1)

    def test_explicit_copy_only(self):
        key = '雪".' * 70
        data = json.dumps({key: ["quoted"]}).encode()
        path = "$[" + json.dumps(key, ensure_ascii=False) + "][0]"
        self.pick(data, "enter 2\nctrl-p 2", copied=path.encode())
        self.pick(data, "enter 2\nctrl-y 2", copied=b'"quoted"')
        self.pick(b"[1.00e+03]", "ctrl-y 2", copied=b"1.00e+03")
        self.pick(b'"' + b"\x7f" * 180000 + b'"', "ctrl-y 1",
                  copied=b'"' + br"\u007f" * 180000 + b'"')
        self.stub("wl-copy", 'sys.exit("private-diagnostic")')
        self.pick(data, "ctrl-p 1", status=1)
        self.assertEqual((self.base / "calls").read_text().splitlines(), ["fzf", "wl-copy"])
        (self.bin / "wl-copy").unlink()
        self.pick(data, "ctrl-y 1", status=1)
        self.assertEqual((self.base / "calls").read_text().splitlines(), ["fzf"])
        self.pick(data, "cancel 1")

    def test_preview_formatters(self):
        data = b"[1.00,true]"
        self.assertEqual(self.preview(data, []).strip(), data.decode())
        self.stub("jq", FORMATTER)
        self.assertIn("1.00", self.preview(data, ["jq"]))
        for body in ('sys.exit("private-diagnostic")', 'print("{")', 'print("[1.0,true]")',
                     'print("[1.00,1]")', 'print("[1.00,false]")'):
            with self.subTest(body=body):
                self.stub("bjq", body)
                self.assertIn("1.00", self.preview(data, ["bjq", "jq"]))
        self.stub("bjq", FORMATTER)
        self.assertIn("1.00", self.preview(data, ["bjq"]))
        lines = self.preview(b"[" + b"0," * 70 + b"1]", ["bjq"]).splitlines()
        self.assertEqual(len(lines), 60)
        self.assertEqual(lines[-1], "... (truncated)")
        text = self.preview(b'"' + b"x" * 65536 + b'"', []).strip()
        self.assertLessEqual(len(text), 512)
        self.assertIn("...", text)

    def test_bat_only_adds_color(self):
        self.stub("bat", r'sys.stdout.buffer.write(data.replace(b"true", b"\x1b[32mtrue\x1b[0m"))')
        self.assertIn("\x1b[32mtrue\x1b[0m", self.preview(b"true", ["bat"]))
        for body in (r'print("\x1b[2Jtrue")', 'print("false")', 'sys.exit("private-diagnostic")'):
            self.stub("bat", body)
            self.assertEqual(self.preview(b"true", ["bat"]).strip(), "true")


if __name__ == "__main__":
    unittest.main()
