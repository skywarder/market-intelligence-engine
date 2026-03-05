#!/usr/bin/env python3
"""Load markdown documents from docs/for-rag/ into the knowledge_documents table.

Usage:
    python scripts/load_rag_documents.py                    # load all .md files
    python scripts/load_rag_documents.py --docs-dir path/   # custom directory
    python scripts/load_rag_documents.py --dry-run           # preview chunks without DB writes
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

# Target ~1000 chars per chunk, overlap ~150 chars
CHUNK_TARGET = 1000
CHUNK_OVERLAP = 150

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+)$", re.MULTILINE)


def chunk_markdown(text: str, source_file: str) -> list[dict[str, str | int | None]]:
    """Split markdown text into chunks by ## headings, then by paragraph boundaries."""
    sections: list[tuple[str | None, str]] = []

    # Split on level-2 headings
    parts = re.split(r"(?=^## )", text, flags=re.MULTILINE)
    for part in parts:
        part = part.strip()
        if not part:
            continue
        heading_match = re.match(r"^##\s+(.+?)$", part, re.MULTILINE)
        if heading_match:
            heading = heading_match.group(1).strip()
            body = part[heading_match.end() :].strip()
        else:
            heading = None
            body = part
        if body:
            sections.append((heading, body))

    chunks: list[dict[str, str | int | None]] = []
    chunk_idx = 0

    for heading, body in sections:
        # If body fits in one chunk, keep it as-is
        if len(body) <= CHUNK_TARGET:
            content = f"{heading}\n\n{body}" if heading else body
            chunks.append({
                "source_file": source_file,
                "section_heading": heading,
                "chunk_index": chunk_idx,
                "content": content,
                "token_count": len(content.split()),
            })
            chunk_idx += 1
            continue

        # Split on double newlines (paragraphs)
        paragraphs = re.split(r"\n{2,}", body)
        current = ""
        for para in paragraphs:
            para = para.strip()
            if not para:
                continue
            if current and len(current) + len(para) + 2 > CHUNK_TARGET:
                content = f"{heading}\n\n{current}" if heading else current
                chunks.append({
                    "source_file": source_file,
                    "section_heading": heading,
                    "chunk_index": chunk_idx,
                    "content": content,
                    "token_count": len(content.split()),
                })
                chunk_idx += 1
                # Overlap: keep tail of current chunk
                if len(current) > CHUNK_OVERLAP:
                    current = current[-CHUNK_OVERLAP:]
                # Start new chunk with overlap + new paragraph
                current = current + "\n\n" + para if current else para
            else:
                current = current + "\n\n" + para if current else para

        # Flush remaining
        if current.strip():
            content = f"{heading}\n\n{current}" if heading else current
            chunks.append({
                "source_file": source_file,
                "section_heading": heading,
                "chunk_index": chunk_idx,
                "content": content,
                "token_count": len(content.split()),
            })
            chunk_idx += 1

    return chunks


async def load_documents(docs_dir: Path, dry_run: bool = False) -> None:
    """Load all .md files from docs_dir into the database."""
    md_files = sorted(docs_dir.glob("*.md"))
    if not md_files:
        logger.warning("No .md files found in %s", docs_dir)
        return

    logger.info("Found %d markdown file(s) in %s", len(md_files), docs_dir)

    all_chunks: list[tuple[str, list[dict[str, str | int | None]]]] = []
    for md_file in md_files:
        text = md_file.read_text(encoding="utf-8")
        source_name = md_file.name
        file_chunks = chunk_markdown(text, source_name)
        all_chunks.append((source_name, file_chunks))
        logger.info("  %s → %d chunk(s)", source_name, len(file_chunks))

    if dry_run:
        for _source_name, file_chunks in all_chunks:
            for chunk in file_chunks:
                logger.info(
                    "[DRY RUN] %s chunk #%d (%d words): %s...",
                    chunk["source_file"],
                    chunk["chunk_index"],
                    chunk["token_count"],
                    str(chunk["content"])[:80].replace("\n", " "),
                )
        total = sum(len(fc) for _, fc in all_chunks)
        logger.info("[DRY RUN] Total: %d chunks (no DB writes)", total)
        return

    # Real loading: import heavy dependencies only when needed
    from mie.db.engine import get_session
    from mie.db.repositories.knowledge_documents import KnowledgeDocumentRepository
    from mie.llm.embeddings import BedrockEmbedder
    from mie.settings import get_settings

    settings = get_settings()
    embedder = BedrockEmbedder(settings)
    total_inserted = 0

    for source_name, file_chunks in all_chunks:
        async with get_session() as session:
            repo = KnowledgeDocumentRepository(session)

            # Idempotent: delete existing chunks for this file
            deleted = await repo.delete_by_source(source_name)
            if deleted:
                logger.info("Deleted %d existing chunk(s) for %s", deleted, source_name)

            for i, chunk in enumerate(file_chunks):
                embedding = embedder.embed_sync(str(chunk["content"]))
                await repo.create(
                    source_file=str(chunk["source_file"]),
                    section_heading=chunk["section_heading"],  # type: ignore[arg-type]
                    chunk_index=int(chunk["chunk_index"]),  # type: ignore[arg-type]
                    content=str(chunk["content"]),
                    token_count=chunk["token_count"],  # type: ignore[arg-type]
                    embedding=embedding,
                )
                total_inserted += 1
                if (i + 1) % 10 == 0:
                    logger.info(
                        "  %s: embedded %d/%d chunks",
                        source_name, i + 1, len(file_chunks),
                    )

            logger.info("  %s: inserted %d chunk(s)", source_name, len(file_chunks))

    logger.info("Done. Total chunks inserted: %d", total_inserted)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Load RAG documents into knowledge_documents table",
    )
    parser.add_argument(
        "--docs-dir",
        type=Path,
        default=Path("docs/for-rag"),
        help="Directory containing .md files (default: docs/for-rag/)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview chunks without writing to database",
    )
    args = parser.parse_args()

    if not args.docs_dir.is_dir():
        logger.error("Directory does not exist: %s", args.docs_dir)
        sys.exit(1)

    asyncio.run(load_documents(args.docs_dir, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
