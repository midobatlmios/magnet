"""Small documents made by hand, good and bad, for the tests of M7.4."""

from __future__ import annotations

import io
import zipfile

from pypdf import PdfWriter

FRENCH = "Procès-verbal : le reçu n° 26DV4507 de l'équipe, 4 500 dirhams à régler"
ENGLISH = "The invoice 88213 needs four approvals before payment"
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def archive(parts: dict[str, str | bytes]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in parts.items():
            z.writestr(name, content)
    return data.getvalue()


def docx(body: str, **beside: str) -> bytes:
    """``body`` is the XML inside ``w:body``."""
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    parts: dict[str, str | bytes] = {
        "[Content_Types].xml": "<Types/>",
        "word/document.xml": f"{head}<w:document {W}><w:body>{body}</w:body></w:document>",
    }
    for name, xml in beside.items():
        parts[f"word/{name}.xml"] = f"{head}<w:x {W}>{xml}</w:x>"
    return archive(parts)


def paragraph(*runs: str) -> str:
    return "<w:p>" + "".join(f"<w:r><w:t>{r}</w:t></w:r>" for r in runs) + "</w:p>"


def pptx(slides: dict[int, str], notes: str = "") -> bytes:
    def slide(text: str) -> str:
        return f"<p:sld {A} xmlns:p='p'><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:sld>"

    parts: dict[str, str | bytes] = {
        f"ppt/slides/slide{n}.xml": slide(text) for n, text in slides.items()
    }
    if notes:
        parts["ppt/notesSlides/notesSlide1.xml"] = slide(notes)
    return archive(parts)


def xlsx(shared: list[str], *sheets: str) -> bytes:
    """``sheets``: the XML of their rows."""
    texts = "".join(f"<si>{t}</si>" for t in shared)
    parts: dict[str, str | bytes] = {"xl/sharedStrings.xml": f"<sst {S}>{texts}</sst>"}
    for n, rows in enumerate(sheets, start=1):
        parts[f"xl/worksheets/sheet{n}.xml"] = (
            f"<worksheet {S}><sheetData>{rows}</sheetData></worksheet>"
        )
    return archive(parts)


def pdf(*pages: str, arabic: str = "") -> bytes:
    """One line of text per page. ``arabic``: shown for the letters A, B, C …, as a real
    PDF does it, with a table that says which shape stands for which letter."""
    objects: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding"
    if arabic:
        table = "".join(f"<{65 + n:02X}> <{ord(c):04X}>\n" for n, c in enumerate(arabic))
        cmap = (
            "/CIDInit /ProcSet findresource begin\nbegincmap\n1 begincodespacerange\n<00> <FF>\n"
            f"endcodespacerange\n{len(arabic)} beginbfchar\n{table}endbfchar\nendcmap\nend"
        ).encode()
        objects += [font + b" /ToUnicode 4 0 R >>", _stream(cmap)]
    else:
        objects += [font + b" >>", b"null"]
    kids = []
    for text in pages:
        kids.append(f"{len(objects) + 1} 0 R")
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources "
            b"<< /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (len(objects) + 2)
        )
        shown = text.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(")
        objects.append(
            _stream(b"BT /F1 12 Tf 50 700 Td (" + shown.replace(b")", b"\\)") + b") Tj ET")
        )
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()
    data = bytearray(b"%PDF-1.4\n")
    places = []
    for number, content in enumerate(objects, start=1):
        places.append(len(data))
        data += b"%d 0 obj\n%s\nendobj\n" % (number, content)
    start = len(data)
    data += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    data += b"".join(b"%010d 00000 n \n" % p for p in places)
    data += b"trailer << /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    return bytes(data + b"startxref\n%d\n%%%%EOF" % start)


def _stream(data: bytes) -> bytes:
    return b"<< /Length %d >>\nstream\n%s\nendstream" % (len(data), data)


def locked_pdf(data: bytes, password: str) -> bytes:
    """An empty password: everybody can open it, but it forbids printing."""
    writer = PdfWriter()
    writer.append(io.BytesIO(data))
    writer.encrypt(password, "owner", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def zip_bomb() -> bytes:
    """About 250 kB that unpack to 250 MB of spaces, in a correct Word document."""
    return docx(f"<w:p><w:r><w:t>start</w:t></w:r>{' ' * 250_000_000}</w:p>")


def xml_bomb() -> bytes:
    """Ten times ten times ten …: a few lines that become gigabytes."""
    lines = "".join(f'<!ENTITY e{n} "{f"&e{n - 1};" * 10}">' for n in range(1, 11))
    xml = (
        f'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e0 "ha">{lines}]>'
        f"<w:document {W}><w:p><w:r><w:t>&e10;</w:t></w:r></w:p></w:document>"
    )
    return archive({"word/document.xml": xml})
