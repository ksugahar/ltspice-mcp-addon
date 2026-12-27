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


def test_a_text_that_only_begins_like_a_sheet_is_left(tmp_path) -> None:
    path = tmp_path / "not.asc"
    path.write_bytes("Version history: café\n".encode("utf-8"))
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


@pytest.mark.parametrize("when", ["before the move", "after the move"])
def test_what_another_program_writes_meanwhile_is_kept(when, tmp_path, monkeypatch) -> None:
    path, real = tmp_path / "a.asc", os.replace
    path.write_bytes(BROKEN["utf-8"])

    def busy(src, dst):
        if when == "before the move":
            path.write_bytes(b"new edit")
        real(src, dst)
        if when == "after the move":
            path.write_bytes(b"new edit")
    monkeypatch.setattr(cli.os, "replace", busy)
    assert cli.main(["--fix-encoding", str(path)]) == 1
    assert path.read_bytes() == b"new edit"
    names = sorted(os.listdir(tmp_path))
    assert names == (["a.asc"] if when == "before the move" else ["a.asc", "a.asc.bak"])
    if len(names) > 1:
        assert (tmp_path / "a.asc.bak").read_bytes() == BROKEN["utf-8"]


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


@pytest.mark.parametrize("step", ["os.replace", "shutil.copymode", "os.rename"])
def test_a_failed_write_leaves_the_sheet_and_no_leftovers(step, tmp_path, monkeypatch) -> None:
    path = tmp_path / "a.asc"
    path.write_bytes(BROKEN["utf-8"])

    module, name = step.split(".")
    real, calls = getattr(getattr(cli, module), name), []

    def refuse_once(*args):
        calls.append(args)
        if len(calls) == 1:
            raise PermissionError("in use")
        return real(*args)
    monkeypatch.setattr(getattr(cli, module), name, refuse_once)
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
