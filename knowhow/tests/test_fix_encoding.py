"""``ltspice-convert --fix-encoding``: sheets saved as LTspice reads them."""
from __future__ import annotations

import codecs
import os
import subprocess
import sys

import pytest

from ltspice_knowhow import cli
from ltspice_knowhow._shared import decode_sheet, repair_sheet_bytes

SHEET = """Version 4
SHEET 1 880 680
WIRE 160 80 0 80
FLAG 0 160 0
FLAG 160 144 0
FLAG 160 80 out
SYMBOL cap 144 80 R0
SYMATTR InstName C1
SYMATTR Value {value}
SYMBOL res -16 64 R0
SYMATTR InstName R1
SYMATTR Value 1k
TEXT -64 340 Left 2 ;{note}
"""
BROKEN = {
    "utf-8": SHEET.format(value="10µ", note="note").encode("utf-8"),
    "utf-8 Japanese": SHEET.format(value="10µ", note="出力フィルタ").encode("utf-8"),
    "utf-8 Greek mu": SHEET.format(value="10μ", note="kΩ").encode("utf-8"),
    "utf-8 mark": codecs.BOM_UTF8 + SHEET.format(value="10u", note="n").encode("utf-8"),
    "utf-16 mark": codecs.BOM_UTF16_LE + SHEET.format(value="10µ", note="出力").encode("utf-16-le"),
    "utf-16 be mark": codecs.BOM_UTF16_BE + SHEET.format(value="10µ", note="出力").encode("utf-16-be"),
    "utf-16 be": SHEET.format(value="10µ", note="出力").encode("utf-16-be"),
}
READ = {
    "ascii": SHEET.format(value="10u", note="n").encode("ascii"),
    "latin-1": SHEET.format(value="10µ", note="n").encode("latin-1"),
    "utf-16": SHEET.format(value="10µ", note="出力").encode("utf-16-le"),
}
UNCLEAR = {
    "shift-jis": SHEET.format(value="10u", note="出力").encode("cp932"),
    "utf-8 cut": SHEET.format(value="10µ", note="n").encode("utf-8") + b"\xe3\x81",
    "utf-8 and latin-1": SHEET.format(value="10µ", note="n").encode("utf-8") + b"\xb5",
}


def _text(raw: bytes) -> str:
    for mark, codec in ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"),
                        (codecs.BOM_UTF16_BE, "utf-16-be")):
        if raw.startswith(mark):
            return raw[len(mark):].decode(codec)
    return raw.decode("utf-16-be" if raw[0] == 0 else "utf-8")


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
@pytest.mark.parametrize("name", BROKEN)
def test_only_the_encoding_changes(name, newline) -> None:
    text = _text(BROKEN[name]).replace("\n", newline.decode())
    codec = {"utf-8": "utf-8", "utf-16": "utf-16-le"}.get(name[:6].strip(), "utf-8")
    codec = "utf-16-be" if " be" in name else codec
    mark = {"utf-8": codecs.BOM_UTF8, "utf-16-le": codecs.BOM_UTF16_LE, "utf-16-be": codecs.BOM_UTF16_BE}[codec]
    raw = (mark if "mark" in name else b"") + text.encode(codec)
    reason, fixed = repair_sheet_bytes(raw)
    assert reason and decode_sheet(fixed) == text
    assert repair_sheet_bytes(fixed) == ("", fixed)


@pytest.mark.parametrize("name", READ)
def test_a_sheet_ltspice_reads_is_left_alone(name, tmp_path, capsys) -> None:
    path = tmp_path / "a.asc"
    path.write_bytes(READ[name])
    assert cli.main(["--fix-encoding", str(tmp_path)]) == 0
    assert path.read_bytes() == READ[name] and os.listdir(tmp_path) == ["a.asc"]
    assert "1 .asc file(s), 0 found to fix, 0 failed" in capsys.readouterr().out


@pytest.mark.parametrize("name", UNCLEAR)
def test_text_of_an_unclear_encoding_is_reported_and_left(name, tmp_path, capsys) -> None:
    path = tmp_path / "a.asc"
    path.write_bytes(UNCLEAR[name])
    for extra in (["--dry-run"], []):
        assert cli.main(["--fix-encoding", *extra, str(tmp_path)]) == 1
        said = capsys.readouterr()
        assert "cannot be told" in said.err and "1 failed" in said.out
    assert path.read_bytes() == UNCLEAR[name] and os.listdir(tmp_path) == ["a.asc"]


@pytest.mark.parametrize("first", ["Version history", "Version 4\nSheet music", "Version 4\nSheet 1\n2\n3"])
def test_a_text_that_only_begins_like_a_sheet_is_left(first, tmp_path) -> None:
    path = tmp_path / "not.asc"
    path.write_bytes(f"{first}: café\n".encode("utf-8"))
    assert cli.main(["--fix-encoding", str(tmp_path)]) == 0
    assert cli.main(["--fix-encoding", "--dry-run", str(path)]) == 1
    assert os.listdir(tmp_path) == ["not.asc"] and path.read_bytes().endswith("é\n".encode("utf-8"))


def test_the_backup_is_the_original_file_itself(tmp_path) -> None:
    path = tmp_path / "a.asc"
    path.write_bytes(BROKEN["utf-8"])
    os.utime(path, (10 ** 9, 10 ** 9))
    before = path.stat().st_ino
    assert cli.main(["--fix-encoding", str(path)]) == 0
    kept = tmp_path / "a.asc.bak"
    assert kept.stat().st_ino == before and kept.stat().st_mtime == 10 ** 9


@pytest.mark.parametrize("when", ["before the move", "after the move", "both"])
def test_what_another_program_writes_meanwhile_is_kept(when, tmp_path, monkeypatch, capsys) -> None:
    path, real = tmp_path / "a.asc", cli._move
    path.write_bytes(BROKEN["utf-8"])

    def busy(src, dst):
        first = str(src) == str(path)
        if first and when != "after the move":
            path.write_bytes(b"edit 1")
        real(src, dst)
        if first and when != "before the move":
            path.write_bytes(b"edit 2")
    monkeypatch.setattr(cli, "_move", busy)
    assert cli.main(["--fix-encoding", str(path)]) == 1
    said = capsys.readouterr().err
    if when == "before the move":
        assert path.read_bytes() == b"edit 1" and os.listdir(tmp_path) == ["a.asc"]
    else:
        assert path.read_bytes() == b"edit 2" and sorted(os.listdir(tmp_path)) == ["a.asc", "a.asc.bak"]
        assert (tmp_path / "a.asc.bak").read_bytes() == (BROKEN["utf-8"] if when == "after the move" else b"edit 1")
        assert "The original is in a.asc.bak" in said


def test_an_interrupt_at_any_line_loses_nothing(tmp_path) -> None:
    raw, line, done = BROKEN["utf-8"], 0, False
    fixed = repair_sheet_bytes(raw)[1]
    while not done:
        folder = tmp_path / str(line)
        folder.mkdir()
        path = folder / "a.asc"
        path.write_bytes(raw)
        (folder / "a.asc.bak").write_bytes(b"older")
        count = [0]

        def trace(frame, event, _arg):
            if frame.f_code.co_name not in ("_replace_keeping_backup", "_move"):
                return None
            if event == "line":
                count[0] += 1
                if count[0] == line + 1:
                    sys.settrace(None)
                    raise KeyboardInterrupt
            return trace
        before = sys.gettrace()
        sys.settrace(trace)
        try:
            cli._replace_keeping_backup(path, raw, fixed)
            done = True
        except KeyboardInterrupt:
            pass
        finally:
            sys.settrace(before)
        assert (folder / "a.asc.bak").read_bytes() == b"older"
        kept = [item.read_bytes() for item in folder.glob("a.asc*")]
        assert raw in kept and path.read_bytes() in (raw, fixed), line
        line += 1
    assert line > 15


@pytest.mark.skipif(os.name != "nt", reason="an open file can be renamed and deleted elsewhere")
def test_a_locked_temporary_file_does_not_stop_the_restoring(tmp_path, monkeypatch, capsys) -> None:
    path, real, held = tmp_path / "a.asc", cli._move, []
    path.write_bytes(BROKEN["utf-8"])

    def hold(src, dst):
        if str(src).endswith(".tmp"):
            held.append(open(src, "rb"))
        real(src, dst)
    monkeypatch.setattr(cli, "_move", hold)
    assert cli.main(["--fix-encoding", str(path)]) == 1
    held[0].close()
    assert path.read_bytes() == BROKEN["utf-8"] and not (tmp_path / "a.asc.bak").exists()
    assert ".tmp was left behind" in capsys.readouterr().err


def test_names_that_only_windows_paths_take_for_equal_are_two_sheets(tmp_path, capsys) -> None:
    for name in ("10\u03a9.asc", "10\u2126.asc"):
        (tmp_path / name).write_bytes(BROKEN["utf-8"])
    assert len(os.listdir(tmp_path)) == 2
    assert cli.main(["--fix-encoding", str(tmp_path)]) == 0
    assert "2 .asc file(s), 2 found to fix, 0 failed" in capsys.readouterr().out


@pytest.mark.skipif(os.name != "nt", reason="names of a Windows folder")
def test_other_spellings_of_a_name_are_one_sheet(tmp_path, monkeypatch, capsys) -> None:
    path = tmp_path / "Circuit.asc"
    path.write_bytes(BROKEN["utf-8"])
    monkeypatch.chdir(tmp_path)
    names = ["CIRCUIT.ASC", "Circuit.asc", str(path), str(tmp_path).upper()]
    assert cli.main(["--fix-encoding", "--dry-run", *names]) == 1
    assert "1 .asc file(s), 1 to fix, 0 failed" in capsys.readouterr().out
    assert cli.main(["--fix-encoding", *names]) == 0
    assert "1 .asc file(s), 1 found to fix, 0 failed" in capsys.readouterr().out
    assert sorted(os.listdir(tmp_path)) == ["Circuit.asc", "Circuit.asc.bak"]


@pytest.mark.skipif(os.name != "nt", reason="names of a Windows folder")
@pytest.mark.parametrize("name, code", [("LongCircuitName.asc", 0), ("LongCircuitName.ascii", 1)])
def test_a_short_name_does_not_replace_the_long_one(name, code, tmp_path) -> None:
    import ctypes
    path = tmp_path / name
    path.write_bytes(BROKEN["utf-8"])
    kernel = ctypes.windll.kernel32
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.CreateFileW(str(path), 0x1F01FF, 7, None, 3, 0, None))
    done = kernel.SetFileShortNameW(handle, "LONGCI~1.ASC")
    kernel.CloseHandle(handle)
    if not done:
        pytest.skip("this drive or account cannot set short names")
    assert cli.main(["--fix-encoding", str(tmp_path / "LONGCI~1.ASC")]) == code
    assert sorted(os.listdir(tmp_path)) == ([name] if code else [name, name + ".bak"])


def test_an_interrupt_after_the_restoring_names_no_backup(tmp_path, monkeypatch, capsys) -> None:
    path, real, calls = tmp_path / "a.asc", cli._move, []
    path.write_bytes(BROKEN["utf-8"])

    def stop(src, dst):
        calls.append(src)
        if len(calls) == 2:
            raise OSError("in use")
        real(src, dst)
        if len(calls) == 3:
            raise KeyboardInterrupt
    monkeypatch.setattr(cli, "_move", stop)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["--fix-encoding", str(path)])
    assert ".bak" not in capsys.readouterr().err
    assert path.read_bytes() == BROKEN["utf-8"] and os.listdir(tmp_path) == ["a.asc"]


def test_an_empty_sheet_without_a_last_newline_is_a_sheet() -> None:
    raw = b"Version 4\nSHEET 1 880 680"
    assert repair_sheet_bytes(codecs.BOM_UTF8 + raw)[1] == raw


@pytest.mark.parametrize("first", [OSError, KeyboardInterrupt])
def test_a_second_interrupt_says_where_the_original_is(first, tmp_path, monkeypatch, capsys) -> None:
    path, real, calls = tmp_path / "a.asc", cli._move, []
    path.write_bytes(BROKEN["utf-8"])

    def stop(src, dst):
        calls.append(src)
        if len(calls) > 1:
            raise first if len(calls) == 2 else KeyboardInterrupt
        real(src, dst)
    monkeypatch.setattr(cli, "_move", stop)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["--fix-encoding", str(path)])
    assert "The original is in a.asc.bak" in capsys.readouterr().err
    assert (tmp_path / "a.asc.bak").read_bytes() == BROKEN["utf-8"] and os.listdir(tmp_path) == ["a.asc.bak"]


def test_an_interrupt_after_the_last_step_claims_no_leftover(tmp_path, monkeypatch, capsys) -> None:
    path, real = tmp_path / "a.asc", cli._move
    path.write_bytes(BROKEN["utf-8"])

    def late(src, dst):
        real(src, dst)
        if str(src).endswith(".tmp"):
            raise KeyboardInterrupt
    monkeypatch.setattr(cli, "_move", late)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["--fix-encoding", str(path)])
    said = capsys.readouterr().err
    assert "left behind" not in said and "The original is in a.asc.bak" in said
    assert path.read_bytes() == repair_sheet_bytes(BROKEN["utf-8"])[1]


def test_a_folder_that_cannot_be_read_is_reported(tmp_path, monkeypatch, capsys) -> None:
    for name in ("sub", "ok"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "a.asc").write_bytes(BROKEN["utf-8"])
    real = os.scandir

    def deny(top):
        if str(top).endswith("sub"):
            raise PermissionError(13, "denied", str(top))
        return real(top)
    monkeypatch.setattr(os, "scandir", deny)
    assert cli.main(["--fix-encoding", str(tmp_path)]) == 1
    said = capsys.readouterr()
    assert "folder not read" in said.err and "1 .asc file(s), 1 found to fix, 1 failed" in said.out


def test_links_and_read_only_files_are_reported_and_left(tmp_path, capsys) -> None:
    path, second = tmp_path / "a.asc", tmp_path / "b.asc"
    path.write_bytes(BROKEN["utf-8"])
    os.link(path, second)
    assert cli.main(["--fix-encoding", str(path)]) == 1
    assert "second name" in capsys.readouterr().err
    second.unlink()
    path.chmod(0o444)
    if not os.access(path, os.W_OK):
        assert cli.main(["--fix-encoding", str(path)]) == 1
        assert "read-only" in capsys.readouterr().err
    path.chmod(0o644)
    assert path.read_bytes() == BROKEN["utf-8"] and os.listdir(tmp_path) == ["a.asc"]


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
def test_a_junction_in_a_folder_is_not_followed(tmp_path) -> None:
    (tmp_path / "scan").mkdir()
    (tmp_path / "other").mkdir()
    out = tmp_path / "other" / "out.asc"
    out.write_bytes(BROKEN["utf-8"])
    subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "scan" / "link"), str(out.parent)],
                   check=True, capture_output=True)
    assert cli.main(["--fix-encoding", str(tmp_path / "scan")]) == 0
    assert out.read_bytes() == BROKEN["utf-8"]


def test_a_folder_is_repaired_and_every_original_kept(tmp_path, capsys) -> None:
    (tmp_path / "sub").mkdir()
    raw = BROKEN["utf-8 Japanese"]
    one, two = tmp_path / "回路.asc", tmp_path / "sub" / "B.ASC"
    for path in (one, two):
        path.write_bytes(raw)
    (tmp_path / "回路.asc.bak").write_bytes(b"older")
    (tmp_path / "key.asc").write_bytes(b"-----BEGIN PGP SIGNATURE-----\n")
    assert cli.main(["--fix-encoding", "--dry-run", str(tmp_path)]) == 1
    assert one.read_bytes() == two.read_bytes() == raw
    assert cli.main(["--fix-encoding", str(tmp_path), str(one)]) == 0
    assert decode_sheet(one.read_bytes()) == decode_sheet(two.read_bytes()) == raw.decode("utf-8")
    assert (tmp_path / "回路.asc.bak").read_bytes() == b"older"
    assert (tmp_path / "回路.asc.bak2").read_bytes() == (tmp_path / "sub" / "B.ASC.bak").read_bytes() == raw
    assert cli.main(["--fix-encoding", "--dry-run", str(tmp_path)]) == 0
    assert not list(tmp_path.rglob("*.tmp"))


@pytest.mark.parametrize("raw", [b"hello", b"", codecs.BOM_UTF8 + b"Version 4\n\xff\n",
                                 codecs.BOM_UTF16_LE + "Version 4\n".encode("utf-16-le") + b"\x00"])
def test_a_named_file_that_is_no_clean_sheet_is_an_error_and_unchanged(raw, tmp_path) -> None:
    path = tmp_path / "a.asc"
    path.write_bytes(raw)
    assert cli.main(["--fix-encoding", str(path)]) == 1
    assert path.read_bytes() == raw and os.listdir(tmp_path) == ["a.asc"]


@pytest.mark.parametrize("step", ["cli._move", "shutil.copymode"])
def test_a_failed_write_leaves_the_sheet_and_no_leftovers(step, tmp_path, monkeypatch) -> None:
    path = tmp_path / "a.asc"
    path.write_bytes(BROKEN["utf-8"])

    module, name = step.split(".")
    owner = cli if module == "cli" else cli.shutil
    real, calls = getattr(owner, name), []

    def refuse_once(*args):
        calls.append(args)
        if len(calls) == 1:
            raise PermissionError("in use")
        return real(*args)
    monkeypatch.setattr(owner, name, refuse_once)
    assert cli.main(["--fix-encoding", str(path)]) == 1
    assert path.read_bytes() == BROKEN["utf-8"] and os.listdir(tmp_path) == ["a.asc"]


def test_a_name_the_console_cannot_show_does_not_stop_the_run(tmp_path) -> None:
    for name in ("回路1.asc", "回路2.asc"):
        (tmp_path / name).write_bytes(BROKEN["utf-8"])
    done = subprocess.run([sys.executable, "-m", "ltspice_knowhow.cli", "--fix-encoding", str(tmp_path)],
                          capture_output=True, env={**os.environ, "PYTHONIOENCODING": "ascii"}, check=False)
    assert done.returncode == 0 and b"2 found to fix, 0 failed" in done.stdout, done.stderr


@pytest.mark.parametrize("extra", [["-o", "x.cir"], ["--to", "cir"], ["--check"], ["--info"]])
def test_other_modes_do_not_mix(extra) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--fix-encoding", "a.asc", *extra])
    with pytest.raises(SystemExit):
        cli.main(["--dry-run", "a.asc"])


@pytest.mark.parametrize("name", BROKEN)
def test_ltspice_reads_the_repaired_sheet(name, tmp_path) -> None:
    from ltspice_knowhow.parser import asc_parser
    exe = asc_parser._find_ltspice_exe()
    if not exe or not asc_parser._has_interactive_windows_desktop():
        pytest.skip("needs LTspice on an interactive desktop")
    path = tmp_path / "a.asc"
    path.write_bytes(BROKEN[name])
    assert cli.main(["--fix-encoding", str(path)]) == 0
    subprocess.run([str(exe), "-netlist", str(path)], timeout=60, check=False)
    raw = path.with_suffix(".net").read_bytes()
    net = raw.decode("utf-16-le" if raw[1:2] == b"\0" else "utf-8")
    assert "C1 out 0 10" + ("μ" if "Greek" in name else "µ") in net
