"""Podział ustawień typu „encje po przecinku”."""
from __future__ import annotations


def split_csv(raw) -> list[str]:
    """Elementy po przecinku bez spacji i pustych; None i pusty napis = pusta lista."""
    return [item.strip() for item in str(raw or "").split(",") if item.strip()]
