"""P4: the two processes that read text use no network. ``test_web_server.py`` shows the same
for Magnet itself.

Windows is asked, because it also knows what is done outside Python: a program that makes a
socket or looks up a name gets ``mswsock.dll`` at that moment, and it stays loaded. The last
test shows that this is so for both programs.
"""

from __future__ import annotations

import ctypes
import io
import socket
from collections.abc import Iterator
from ctypes import wintypes
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.annotations import Link
from pypdf.generic import DictionaryObject, NameObject, TextStringObject

from magnet.text import process as module
from magnet.text.documents import Problem, Unreadable
from magnet.text.permission import TextKind
from magnet.text.process import TextProcess
from magnet.text.reader import TextReader, document_process, picture_process
from tests import documents as make
from tests.pictures import picture, saved

pytestmark = pytest.mark.windows
# The first one is enough; the others say what was tried.
NETWORK = {"mswsock.dll", "dnsapi.dll", "winhttp.dll", "wininet.dll", "webio.dll"}
WORD = "zyxomatique"

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.K32EnumProcessModulesEx.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
]  # fmt: skip
_k32.K32GetModuleBaseNameW.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD,
]  # fmt: skip
_k32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.c_void_p,
]  # fmt: skip
_READ, _ALL = 0x0400 | 0x0010, 3


def libraries(process: TextProcess) -> set[str]:
    """What Windows has loaded for it until now."""
    assert process.pid is not None
    handle = _k32.OpenProcess(_READ, False, process.pid)
    assert handle, ctypes.get_last_error()
    try:
        found, size = (ctypes.c_void_p * 2048)(), wintypes.DWORD()
        assert _k32.K32EnumProcessModulesEx(
            handle, found, ctypes.sizeof(found), ctypes.byref(size), _ALL
        )
        names = set()
        for library in found[: size.value // ctypes.sizeof(ctypes.c_void_p)]:
            name = ctypes.create_unicode_buffer(260)
            assert _k32.K32GetModuleBaseNameW(handle, library, name, 260)
            names.add(name.value.lower())
    finally:
        _k32.CloseHandle(handle)
    assert "kernel32.dll" in names
    return names


class _Members(ctypes.Structure):
    _fields_ = (
        ("all", wintypes.DWORD),
        ("listed", wintypes.DWORD),
        ("pids", ctypes.c_size_t * 20),
    )


def programs(process: TextProcess) -> set[str]:
    """Which ones run for it: another one could use the network in its place. None may have
    ended, because nobody could say which it was."""
    assert process._job is not None
    used, members = module._Accounting(), _Members()
    for kind, answer in ((module._ACCOUNTING, used), (3, members)):
        assert module._k32.QueryInformationJobObject(
            process._job._handle, kind, ctypes.byref(answer), ctypes.sizeof(answer), None
        )
    assert used.processes == members.listed, "a program was started and has ended"
    names = set()
    for pid in members.pids[: members.listed]:
        handle = _k32.OpenProcess(0x1000, False, pid)
        name, size = ctypes.create_unicode_buffer(1000), wintypes.DWORD(1000)
        assert handle and _k32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size))
        _k32.CloseHandle(handle)
        names.add(Path(name.value).name.lower())
    return names


@pytest.fixture
def listener() -> Iterator[socket.socket]:
    """An address on this PC that the files below invite to visit."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(0.5)
        yield server


def inviting(address: str) -> dict[str, tuple[bytes, TextKind]]:
    writer = PdfWriter()
    writer.append(io.BytesIO(make.pdf(f"{WORD} {address}")))
    writer.add_annotation(0, Link(rect=(50, 690, 300, 720), url=address))
    visit = {NameObject("/S"): NameObject("/URI"), NameObject("/URI"): TextStringObject(address)}
    writer.root_object[NameObject("/OpenAction")] = DictionaryObject(visit)  # when it opens
    pdf = io.BytesIO()
    writer.write(pdf)
    template = f'<Relationship Id="r1" TargetMode="External" Target="{address}"/>'
    word = {
        "word/document.xml": f"<w:document {make.W}>{make.paragraph(WORD)}</w:document>",
        "word/_rels/document.xml.rels": f"<Relationships>{template}</Relationships>",
    }
    entity = f'<!DOCTYPE x [<!ENTITY e SYSTEM "{address}">]><x>&e;</x>'
    return {
        "a.pdf": (pdf.getvalue(), TextKind.PDF),
        "a.docx": (make.archive({**word}), TextKind.OFFICE),
        "entity.docx": (make.archive({"word/document.xml": entity}), TextKind.OFFICE),
        "a.html.txt": (f"{WORD} <img src='{address}'>".encode(), TextKind.PLAIN),
        "broken.pdf": (pdf.getvalue()[:300], TextKind.PDF),
        "a.png": (saved(picture(lines=("The invoice needs", address))), TextKind.PICTURE),
        "broken.png": (saved(picture())[:40], TextKind.PICTURE),
    }


def test_reading_uses_no_network(listener: socket.socket, tmp_path: Path) -> None:
    address = f"http://127.0.0.1:{listener.getsockname()[1]}/"
    reader = TextReader()
    read, refused = {}, {}
    try:
        for name, (data, kind) in inviting(address).items():
            (tmp_path / name).write_bytes(data)
            try:
                read[name] = reader.read(str(tmp_path / name), kind).body
            except Unreadable as exc:
                refused[name] = exc.problem
        # The same PDF as a picture of its page, by the helper of Windows
        read["page"] = reader.read_pages(str(tmp_path / "a.pdf"), (0,)).body

        # They did their work
        assert all(WORD in read[name] for name in ("a.pdf", "a.docx", "a.html.txt"))
        assert "invoice" in read["a.png"] and read["page"]
        assert set(refused.values()) == {Problem.DAMAGED}
        assert set(refused) == {"entity.docx", "broken.pdf", "broken.png"}
        for helper in (reader.documents, reader.pictures):
            assert not libraries(helper) & NETWORK, helper.name
            itself = Path(helper.command[0]).name.lower()
            # Windows gives every program of this kind its conhost.exe
            assert {itself} <= programs(helper) <= {itself, "conhost.exe"}
        with pytest.raises(TimeoutError):
            listener.accept()
    finally:
        reader.close()


POWERSHELL_READY = '; [Console]::Out.Write("ready`n"); [Console]::Out.Flush(); Start-Sleep 60'
PYTHON_READY = "\nimport sys, time; print('ready', flush=True); time.sleep(60)"


@pytest.mark.parametrize(
    ("real", "code"),
    [
        (document_process(), "import socket; socket.socket()" + PYTHON_READY),
        (document_process(), "import socket; socket.getaddrinfo('localhost', 80)" + PYTHON_READY),
        (picture_process(), "$s = [Net.Sockets.UdpClient]::new(0)" + POWERSHELL_READY),
        (picture_process(), "$a = [Net.Dns]::GetHostAddresses('localhost')" + POWERSHELL_READY),
    ],
    ids=["python socket", "python name", "powershell socket", "powershell name"],
)
def test_the_network_would_be_seen(real: TextProcess, code: str) -> None:
    """The same two programs, with code that uses it: on this PC only, nothing is sent out."""
    command = [*real.command[:-2], "-c", code]
    if real.name == "pictures":
        command = [*real.command[:-1], code]
    process = TextProcess("test", command, real._env, 30)
    try:
        process._start()
        assert "mswsock.dll" in libraries(process)
    finally:
        process.close()
