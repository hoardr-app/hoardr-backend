"""Wishlist ↔ open-to-trade matching (Phase C; multi-party chains in v2, ARCHITECTURE.md
§6.3). Matching rule from the contract: same catalog entry, or pg_trgm title similarity
≥ 0.5 (ix_items_title_trgm already exists). Not built yet — see app/core/stubs.py."""

from fastapi import APIRouter

from app.core.stubs import add_stubs

router = APIRouter(tags=["matching"])

add_stubs(router, [("GET", "/matches/suggested", "listSuggestedMatches")])
