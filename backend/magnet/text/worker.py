"""The process that reads documents: ``python -m magnet.text.worker`` (D69).

It gets the bytes of one file after the other from ``reader.py`` and gives the text back.
It never opens a file. ``process.py`` limits its memory and stops it when it hangs. It ends
by itself when Magnet does, because its input closes.

A request is a line of JSON (``kind``, ``size``, ``more``) and then the bytes. An answer is
one line of JSON.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from typing import Any

from magnet.text.documents import DocumentText, Problem, Unreadable, office, plain
from magnet.text.pdf import pdf


def read(kind: str, data: bytes, more: bool) -> DocumentText:
    if kind == "pdf":
        return pdf(data)
    if kind == "office":
        return office(data)
    return plain(data, more=more)


def answer(kind: str, data: bytes, more: bool) -> dict[str, Any]:
    try:
        return asdict(read(kind, data, more))
    except Unreadable as exc:
        return {"problem": exc.problem}
    except MemoryError:
        return {"problem": Problem.TOO_MUCH}
    except Exception:  # never its message: it can quote the file
        return {"problem": Problem.DAMAGED}


def main() -> int:
    source, target = sys.stdin.buffer, sys.stdout.buffer
    target.write(b"ready\n")
    target.flush()
    while line := source.readline():
        request = json.loads(line)
        data = source.read(request["size"])
        if len(data) != request["size"]:
            break  # Magnet ended
        target.write(json.dumps(answer(request["kind"], data, request["more"])).encode() + b"\n")
        target.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
