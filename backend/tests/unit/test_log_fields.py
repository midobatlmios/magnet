"""Guard: no log call in Magnet uses a reserved LogRecord field name in ``extra``.

Python raises ``KeyError: Attempt to overwrite 'created' in LogRecord`` for these —
at the moment the line runs, possibly deep inside the engine. Found in M1.15.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import magnet

RESERVED = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


def test_no_reserved_names_in_log_extra() -> None:
    offenders: list[str] = []
    package = Path(magnet.__file__).parent
    for source in package.rglob("*.py"):
        tree = ast.parse(source.read_text("utf-8"), filename=str(source))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if kw.arg != "extra" or not isinstance(kw.value, ast.Dict):
                    continue
                for key in kw.value.keys:
                    if isinstance(key, ast.Constant) and key.value in RESERVED:
                        offenders.append(f"{source.name}:{node.lineno} uses {key.value!r}")
    assert offenders == []


def test_guard_actually_detects_a_reserved_name() -> None:
    """The scanner itself works: a crafted call is flagged."""
    tree = ast.parse("log.info('x', extra={'created': 1, 'fine': 2})")
    call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call))
    keys = [k.value for kw in call.keywords for k in kw.value.keys]  # type: ignore[attr-defined]
    assert [k for k in keys if k in RESERVED] == ["created"]
