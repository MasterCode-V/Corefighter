"""One-shot: import WordPress EXPERIENCE posts into CF articles.

  PYTHONPATH=/code python -m scripts.import_wordpress_articles
  PYTHONPATH=/code python -m scripts.import_wordpress_articles --max-posts 20
  PYTHONPATH=/code python -m scripts.import_wordpress_articles --no-images
"""
from __future__ import annotations

import argparse
import asyncio
import json

from app.core.database import AsyncSessionFactory
from app.services.wordpress_import import import_wordpress_articles


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-posts", type=int, default=None)
    parser.add_argument("--no-images", action="store_true")
    parser.add_argument("--sync-corpus", action="store_true")
    parser.add_argument(
        "--all-authors",
        action="store_true",
        help="Import every EXPERIENCE post (default: only corefighter-api author)",
    )
    args = parser.parse_args()

    async with AsyncSessionFactory() as db:
        result = await import_wordpress_articles(
            db,
            download_images=not args.no_images,
            sync_corpus=args.sync_corpus,
            max_posts=args.max_posts,
            only_corefighter_author=not args.all_authors,
        )
    print(json.dumps({k: v for k, v in result.items() if k != "details"}, ensure_ascii=False, indent=2))
    print("sample:")
    for row in (result.get("details") or [])[:10]:
        print(" ", row)


if __name__ == "__main__":
    asyncio.run(main())
