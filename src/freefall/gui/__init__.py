"""Freefall Windows Desktop App (Skydive-style light floating voice & screen companion)."""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    from .app import run_app

    args = sys.argv[1:] if argv is None else argv
    return run_app(start_in_tray="--tray" in args)


__all__ = ["main"]
