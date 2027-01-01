"""The words in a PDF, with ``pypdf`` (roadmap M7.4, D66, D69). Runs in ``worker.py`` only.

Pages that are pictures have no text; their numbers are returned for M7.5.

Arabic is left out: a PDF stores the shapes of letters in the order they are drawn, and
``pypdf`` does not put them back together. What comes out cannot be searched. Numbers stay;
``pypdf`` often puts them directly against an Arabic word.
"""

from __future__ import annotations

import io
import logging
import re
import time

from pypdf import PdfReader
from pypdf.errors import DependencyError, FileNotDecryptedError, WrongPasswordError

from magnet.text.documents import Collector, DocumentText, Problem, Unreadable

MAX_PAGES = 300
ENOUGH_S = 15.0  # then the pages read so far have to do
FEW = 15  # letters and digits; a page with fewer is a picture with a page number

_ARABIC = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]+")

# AES needs a compiled package that we do not have, even if the password is empty.
_LOCKED = (DependencyError, FileNotDecryptedError, WrongPasswordError)

logging.getLogger("pypdf").disabled = True  # it can quote the file


def pdf(data: bytes) -> DocumentText:
    if b"%PDF-" not in data[:1024]:
        raise Unreadable(Problem.OTHER_KIND)
    until = time.monotonic() + ENOUGH_S
    try:
        reader = PdfReader(io.BytesIO(data))
        # Many files only forbid printing or copying: the password to open them is empty.
        if reader.is_encrypted and not reader.decrypt(""):
            raise Unreadable(Problem.ENCRYPTED)
        count = len(reader.pages)
    except (Unreadable, MemoryError):
        raise
    except _LOCKED as exc:
        raise Unreadable(Problem.ENCRYPTED) from exc
    except Exception as exc:  # pypdf lets many kinds through for a broken file
        raise Unreadable(Problem.DAMAGED) from exc

    found = Collector()
    scanned: list[int] = []
    failed = 0
    for number in range(min(count, MAX_PAGES)):
        if found.cut or time.monotonic() > until:
            found.cut = True
            break
        try:
            text = reader.pages[number].extract_text()
        except MemoryError:
            raise
        except _LOCKED as exc:
            raise Unreadable(Problem.ENCRYPTED) from exc
        except Exception:  # one bad page does not spoil the others
            failed += 1
            continue
        if sum(map(str.isalnum, text)) < FEW:
            scanned.append(number)
        found.add(_ARABIC.sub(" ", text) + "\n")
    if failed and failed == min(count, MAX_PAGES):
        raise Unreadable(Problem.DAMAGED)
    found.cut |= count > MAX_PAGES or failed > 0
    return found.done(tuple(scanned))
