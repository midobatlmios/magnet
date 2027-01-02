"""M7.4: the words in Office files, plain text and PDFs, and what is refused."""

from __future__ import annotations

import codecs
import itertools

import pytest
from pypdf.errors import DependencyError

from magnet.text import documents
from magnet.text import pdf as pdf_module
from magnet.text.documents import MAX_CHARS, DocumentText, Problem, Unreadable, office, plain
from magnet.text.pdf import pdf
from magnet.text.worker import answer
from tests import documents as make
from tests.documents import ENGLISH, FRENCH, paragraph


def refused(work: object, data: bytes) -> Problem:
    assert callable(work)
    with pytest.raises(Unreadable) as found:
        work(data)
    return found.value.problem


# ------------------------------------------------------------------ plain text


@pytest.mark.parametrize(
    "data",
    [
        FRENCH.encode(),
        codecs.BOM_UTF8 + FRENCH.encode(),
        FRENCH.encode("utf-16"),
        codecs.BOM_UTF16_BE + FRENCH.encode("utf-16-be"),
        FRENCH.encode("cp1252"),
    ],
)
def test_plain_text_in_each_encoding(data: bytes) -> None:
    assert plain(data) == DocumentText(FRENCH)


def test_plain_text_that_was_cut() -> None:
    whole = "é" * 10
    found = plain(whole.encode()[:-1], more=True)  # in the middle of a letter
    assert found == DocumentText("é" * 9, cut=True)
    assert plain(b"a" * (MAX_CHARS + 1)) == DocumentText("a" * MAX_CHARS, cut=True)
    assert plain(b"") == DocumentText("")
    assert plain("بيان".encode()).body == "بيان"  # Arabic is only a problem in PDFs


def test_a_program_called_txt() -> None:
    assert refused(plain, b"MZ\x90\x00\x03\x00") is Problem.OTHER_KIND


# ------------------------------------------------------------------ Office


def test_word() -> None:
    body = (
        paragraph("Procès-", "verbal")  # one word in two runs, as Word likes to do
        + "<w:p><w:pPr><w:tabs><w:tab w:val='left'/></w:tabs></w:pPr>"
        "<w:r><w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c &amp; d</w:t></w:r></w:p>"
        "<w:p><w:del><w:r><w:delText>deleted</w:delText></w:r></w:del>"
        "<w:r><w:instrText>PAGE</w:instrText></w:r></w:p>"
        "<mc:AlternateContent xmlns:mc='mc'><mc:Choice>" + paragraph("box") + "</mc:Choice>"
        "<mc:Fallback>" + paragraph("box") + "</mc:Fallback></mc:AlternateContent>"
    )
    data = make.docx(body, header1=paragraph("head"), footnotes=paragraph("note"), styles="no")
    assert office(data).body.splitlines() == [
        "Procès-verbal",
        "a\tb",
        "c & d",
        "box",
        "note",
        "head",
    ]


def test_powerpoint_in_the_order_of_the_slides() -> None:
    data = make.pptx({10: "ten", 2: FRENCH, 1: "one"}, notes="spoken")
    assert office(data).body.splitlines() == ["one", FRENCH, "ten", "spoken"]


def test_excel() -> None:
    shared = ["<t>Devis</t>", "<r><t>rési</t></r><r><t>stance</t></r><rPh><t>x</t></rPh>"]
    rows = (
        '<row><c t="s"><v>0</v></c><c><v>4500.5</v></c><c t="b"><v>1</v></c></row>'
        '<row><c t="s"><v>1</v></c><c t="e"><v>#REF!</v></c><c t="s"><v>99</v></c>'
        '<c t="str"><f>A1</f><v>result</v></c><c t="inlineStr"><is><t>inline</t></is></c></row>'
    )
    data = make.xlsx(shared, rows, '<row><c t="s"><v>0</v></c></row>')
    assert [line.split() for line in office(data).body.splitlines()] == [
        ["Devis", "4500.5"],
        ["résistance", "result", "inline"],
        ["Devis"],
    ]


def test_a_very_long_document_is_cut() -> None:
    found = office(make.docx(paragraph("word " * 50_000) + paragraph("end")))
    assert found.cut and len(found.body) <= MAX_CHARS and "end" not in found.body


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (b"", Problem.OTHER_KIND),
        (b"%PDF-1.4", Problem.OTHER_KIND),
        (make.archive({"photo.jpg": b"x"}), Problem.OTHER_KIND),  # an ordinary zip file
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(500), Problem.ENCRYPTED),
        (make.docx(paragraph(ENGLISH))[:200], Problem.DAMAGED),
        (make.docx("<w:p><w:r>"), Problem.DAMAGED),
        (make.xml_bomb(), Problem.DAMAGED),
        (make.xlsx(["<t>a</t>"], '<row><c t="s"><v>no number</v></c></row>'), Problem.DAMAGED),
    ],
)
def test_office_files_that_are_refused(data: bytes, problem: Problem) -> None:
    assert refused(office, data) is problem


def test_a_zip_bomb_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents, "MAX_UNPACKED", 1_000_000)
    data = make.docx(f"<w:p>{' ' * 2_000_000}</w:p>")
    assert len(data) < 10_000
    assert refused(office, data) is Problem.TOO_LARGE
    monkeypatch.setattr(documents, "MAX_SHARED", 100)
    assert refused(office, make.xlsx(["<t>0123456789</t>"] * 20, "")) is Problem.TOO_LARGE


def test_a_part_with_a_password() -> None:
    data = bytearray(make.docx(paragraph("x")))
    for mark, flags in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = -1
        while (at := data.find(mark, at + 1)) >= 0:
            data[at + flags] |= 1
    assert refused(office, bytes(data)) is Problem.ENCRYPTED


# ------------------------------------------------------------------ PDF


def test_pdf() -> None:
    found = pdf(make.pdf(FRENCH, ENGLISH))
    assert found == DocumentText(f"{FRENCH}\n{ENGLISH}")


def test_pages_that_are_pictures_are_named() -> None:
    assert pdf(make.pdf(ENGLISH, "", "- 3 -")).scanned == (1, 2)


def test_arabic_in_a_pdf_is_left_out() -> None:
    data = make.pdf("ABC 2026 DE, FABCDEF (15)", arabic="بياننو")
    found = pdf(data)
    assert found.body.split() == ["2026", "(", ",", "15)"]  # the numbers stay
    assert found.scanned == ()  # it does have text, so M7.5 need not look at it


def test_a_long_pdf_is_read_in_part(monkeypatch: pytest.MonkeyPatch) -> None:
    data = make.pdf(*(f"page number {n} of this file" for n in range(4)))
    monkeypatch.setattr(pdf_module, "MAX_PAGES", 2)
    found = pdf(data)
    assert found.cut and "number 1" in found.body and "number 2" not in found.body
    monkeypatch.setattr(pdf_module, "MAX_PAGES", 300)
    ticks = itertools.count(0, 6)
    monkeypatch.setattr(pdf_module.time, "monotonic", lambda: next(ticks))
    found = pdf(data)
    assert found.cut and "number 1" in found.body and "number 2" not in found.body


def test_one_bad_page_does_not_spoil_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    data = make.pdf(ENGLISH, "bad page with enough text", FRENCH)
    real = pdf_module.PdfReader

    class Reader(real):  # type: ignore[valid-type, misc]
        @property
        def pages(self) -> list[object]:
            pages = list(super().pages)
            return [pages[0], None, pages[2]]

    monkeypatch.setattr(pdf_module, "PdfReader", Reader)
    assert pdf(data) == DocumentText(f"{ENGLISH}\n{FRENCH}", cut=True)
    monkeypatch.setattr(Reader, "pages", [None, None])
    assert refused(pdf, data) is Problem.DAMAGED


def test_pdf_with_a_password() -> None:
    assert refused(pdf, make.locked_pdf(make.pdf(ENGLISH), "secret")) is Problem.ENCRYPTED
    assert pdf(make.locked_pdf(make.pdf(ENGLISH), "")).body == ENGLISH  # only forbids printing


def test_pdf_with_an_encryption_we_cannot_undo(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> str:
        raise DependencyError("cryptography is needed")

    monkeypatch.setattr("pypdf.PageObject.extract_text", fail)
    assert refused(pdf, make.pdf(ENGLISH)) is Problem.ENCRYPTED


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (b"", Problem.OTHER_KIND),
        (b"MZ\x90", Problem.OTHER_KIND),
        (b"%PDF-1.4 nope", Problem.DAMAGED),
        (make.pdf(ENGLISH)[:150], Problem.DAMAGED),
    ],
)
def test_pdfs_that_are_refused(data: bytes, problem: Problem) -> None:
    assert refused(pdf, data) is problem


# ------------------------------------------------------------------ what the process answers


def test_only_some_problems_are_worth_another_try() -> None:
    again = {p for p in Problem if p.again}
    assert again == {Problem.TOO_SLOW, Problem.TOO_MUCH, Problem.NOT_NOW, Problem.NOT_STARTED}


def test_an_answer_never_quotes_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(data: bytes) -> DocumentText:
        raise ValueError(f"cannot read {data!r}")

    monkeypatch.setattr("magnet.text.worker.office", fail)
    assert answer("office", b"secret", False) == {"problem": "damaged"}

    def too_much(data: bytes) -> DocumentText:
        raise MemoryError

    monkeypatch.setattr("magnet.text.worker.pdf", too_much)
    assert answer("pdf", b"", False) == {"problem": "too_much"}
    assert answer("plain", b"abc", True) == {"body": "abc", "cut": True, "scanned": ()}
