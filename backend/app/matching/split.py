"""Family-disjoint dataset splitting and leakage auditing (Phase 0a).

A "family" is brand + order-insensitive core model, so every colour/size/pack/store variant of one product
lands in the same split. Learned components fit on `train`, calibrate on `dev`, and report on `test`.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from typing import Any

from rapidfuzz import fuzz

TRAIN_PCT, DEV_PCT = 70, 15  # remaining 15% is test
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def family_key(spec: dict[str, Any]) -> str:
    brand = _NON_ALNUM.sub("", str(spec.get("brand") or "").casefold())
    toks = sorted(t for t in _NON_ALNUM.split(str(spec.get("core_model") or "").casefold()) if t)
    return f"{brand}|{' '.join(toks)}"


def assign_split(family: str) -> str:
    bucket = int(hashlib.sha256(family.encode("utf-8")).hexdigest(), 16) % 100
    if bucket < TRAIN_PCT:
        return "train"
    if bucket < TRAIN_PCT + DEV_PCT:
        return "dev"
    return "test"


def _listings(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in rows:
        for k in ("source_spec", "cand_spec"):
            if r.get(k):
                out.append(r[k])
    return out


def _sets(rows: list[dict[str, Any]]) -> dict[str, set[str]]:
    ls = _listings(rows)
    return {
        "families": {family_key(s) for s in ls},
        "gtins": {s["gtin"] for s in ls if s.get("gtin")},
        "urls": {s["url"] for s in ls if s.get("url")},
        "titles": {re.sub(r"\s+", " ", s["title"].casefold()) for s in ls if s.get("title")},
    }


def overlap_report(a_rows: list[dict[str, Any]], b_rows: list[dict[str, Any]], near_dup_ratio: int = 95) -> dict[str, int]:
    a, b = _sets(a_rows), _sets(b_rows)
    rep = {k: len(a[k] & b[k]) for k in a}
    exact_titles = a["titles"] & b["titles"]
    rep["near_duplicate_titles"] = sum(
        1 for ta in a["titles"] - exact_titles
        if any(fuzz.ratio(ta, tb) >= near_dup_ratio for tb in b["titles"] - exact_titles)
    ) if len(a["titles"]) * len(b["titles"]) <= 4_000_000 else -1
    return rep
