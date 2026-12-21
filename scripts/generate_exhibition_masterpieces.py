"""Одноразовая генерация 10 стартовых шедевров для Арт-выставки через СОЮЗ."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.database.db import init_db
from backend.services.art_exhibition_service import ArtExhibitionService


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate 10 Art Exhibition masterpieces via SOUZ")
    parser.add_argument("--overwrite", action="store_true", help="Regenerate existing seed files")
    args = parser.parse_args()

    init_db()
    svc = ArtExhibitionService()
    res = svc.seed_masterpieces_via_souz(overwrite=args.overwrite)
    print(
        f"Generated: {len(res['generated'])}, Skipped: {len(res['skipped'])}, Errors: {len(res['errors'])}"
    )
    for err in res["errors"]:
        print("ERROR:", err)
    return 0 if not res["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
