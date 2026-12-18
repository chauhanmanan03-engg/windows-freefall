"""Freefall Windows Desktop App (Skydive-style floating voice & screen companion)."""

from __future__ import annotations


def main() -> int:
    from .app import run_app

    return run_app()


__all__ = ["main"]
