#!/usr/bin/env python3
"""Apify Actor entry point — AI Tools Scraper (Show HN, Launch HN & GitHub).

Uses the official Apify SDK: Actor.init() → Actor.get_input() → Actor.push_data()
→ Actor.set_value("STATS", ...) → Actor.exit().

Run locally:
  APIFY_LOCAL_STORAGE_DIR=./apify_storage python main.py
  (or `apify run` with the Apify CLI)
"""
from __future__ import annotations

import asyncio

from apify import Actor

from scraper import DEFAULT_QUERIES, collect


def _normalize_queries(value) -> list[str]:
    """Accept a list, a comma-separated string, or nothing."""
    if value is None:
        return list(DEFAULT_QUERIES)
    if isinstance(value, str):
        items = [q.strip() for q in value.split(",") if q.strip()]
        return items or list(DEFAULT_QUERIES)
    if isinstance(value, list):
        items = [str(q).strip() for q in value if str(q).strip()]
        return items or list(DEFAULT_QUERIES)
    return list(DEFAULT_QUERIES)


def _int_in_range(value, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


async def main() -> None:
    await Actor.init()
    try:
        actor_input = await Actor.get_input() or {}

        queries = _normalize_queries(actor_input.get("queries") or actor_input.get("searchQueries"))
        max_items = _int_in_range(actor_input.get("maxItems"), 300, 1, 5000)
        min_points = _int_in_range(actor_input.get("minPoints"), 5, 0, 100000)
        days = _int_in_range(actor_input.get("days"), 365, 1, 3650)
        enrich_github = bool(actor_input.get("enrichGithub", True))
        # The token can come from the input field or from the APIFY/GITHUB env var.
        github_token = (actor_input.get("githubToken") or "").strip() or None

        Actor.log.info(
            f"Scraping AI tools: queries={len(queries)}, maxItems={max_items}, "
            f"minPoints={min_points}, days={days}, enrichGithub={enrich_github}"
        )

        rows, stats = await asyncio.to_thread(
            collect,
            queries=queries,
            max_items=max_items,
            min_points=min_points,
            days=days,
            enrich_github=enrich_github,
            github_token=github_token,
            log=Actor.log.info,
        )

        for row in rows:
            await Actor.push_data(row)

        await Actor.set_value("STATS", stats, content_type="application/json")
        Actor.log.info(
            f"Done: pushed {len(rows)} records | GitHub verified: {stats['github_verified']} | "
            f"rejected: {stats['rejected_total']}"
        )
    finally:
        await Actor.exit()


if __name__ == "__main__":
    asyncio.run(main())
