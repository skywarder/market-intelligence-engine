#!/usr/bin/env python3
"""Bulk-load keywords from docs/keywords-to-track.md into the keywords table.

Usage:
    python scripts/load_keywords.py                          # load from default file
    python scripts/load_keywords.py --file path/to/file.md  # custom file
    python scripts/load_keywords.py --dry-run                # preview without DB writes
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

# Lines to skip regardless of content
_SKIP_PREFIXES = (
    "#",       # headings
    "---",     # separators
    "┌", "├", "│", "└", "┤", "┼",  # table borders
    "Response strategy",
    "The bot",
)

_MAX_KEYWORD_LEN = 60


def extract_keywords(text: str) -> list[str]:
    """Parse comma-separated keywords from the markdown file."""
    keywords: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if any(line.startswith(p) for p in _SKIP_PREFIXES):
            continue
        # Skip pure English description lines (no commas, no Cyrillic)
        if "," not in line and not re.search(r"[а-яёА-ЯЁ]", line):
            continue

        # Remove inline label like "Russian:" at start
        line = re.sub(r"^[A-Za-z\s]+:\s*", "", line)
        # Remove "Watch for phrases like:" prefix
        line = re.sub(r"(?i)watch for phrases like:\s*", "", line)

        for token in line.split(","):
            # Strip whitespace and surrounding quotes
            word = token.strip().strip('"').strip("«»").strip()
            # Skip empty, too long, or clearly structural tokens
            if not word or len(word) > _MAX_KEYWORD_LEN:
                continue
            # Skip tokens that are mostly English prose (no Cyrillic and > 3 words)
            is_cyrillic = bool(re.search(r"[а-яёА-ЯЁ]", word))
            word_count = len(word.split())
            if not is_cyrillic and word_count > 3:
                continue
            keywords.append(word.lower())

    # Deduplicate while preserving order
    seen: set[str] = set()
    result: list[str] = []
    for kw in keywords:
        if kw not in seen:
            seen.add(kw)
            result.append(kw)

    return result


async def load_keywords(keywords_file: Path, dry_run: bool = False, no_ssl: bool = False) -> None:
    text = keywords_file.read_text(encoding="utf-8")
    keywords = extract_keywords(text)

    if not keywords:
        logger.warning("No keywords found in %s", keywords_file)
        return

    logger.info("Parsed %d unique keywords from %s", len(keywords), keywords_file)

    if dry_run:
        for kw in keywords:
            logger.info("[DRY RUN] %s", kw)
        logger.info("[DRY RUN] Total: %d keywords (no DB writes)", len(keywords))
        return

    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from mie.db.engine import build_engine, build_session_factory
    from mie.db.models import Keyword
    from mie.settings import get_settings

    settings = get_settings()
    ssl_ca = None if no_ssl else settings.db_ssl_ca
    engine = build_engine(settings.database_url, ssl_ca=ssl_ca)
    session_factory = build_session_factory(engine)

    inserted = 0
    skipped = 0

    async with session_factory() as session:
        for word in keywords:
            stmt = (
                pg_insert(Keyword)
                .values(word=word)
                .on_conflict_do_nothing(index_elements=["word"])
            )
            result = await session.execute(stmt)
            if result.rowcount:
                inserted += 1
            else:
                skipped += 1
        await session.commit()

    logger.info("Done. Inserted: %d, skipped (already existed): %d", inserted, skipped)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Bulk-load keywords into the keywords table",
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=Path("docs/keywords-to-track.md"),
        help="Markdown file with keywords (default: docs/keywords-to-track.md)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview parsed keywords without writing to database",
    )
    parser.add_argument(
        "--no-ssl",
        action="store_true",
        help="Disable SSL for DB connection (use when running locally without the RDS CA cert)",
    )
    args = parser.parse_args()

    if not args.file.is_file():
        logger.error("File does not exist: %s", args.file)
        sys.exit(1)

    asyncio.run(load_keywords(args.file, dry_run=args.dry_run, no_ssl=args.no_ssl))


if __name__ == "__main__":
    main()
