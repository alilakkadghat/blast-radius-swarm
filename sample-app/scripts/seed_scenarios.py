"""Helper CLI to reset/seed the sample app database and inspect benchmark scenarios."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SAMPLE_APP_DIR = ROOT_DIR / "sample-app"
if str(SAMPLE_APP_DIR) not in sys.path:
    sys.path.insert(0, str(SAMPLE_APP_DIR))

from backend import db  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed sample-app SQLite DB or list scenario patches.")
    parser.add_argument("--list-scenarios", action="store_true", help="List available benchmark patches")
    parser.add_argument("--seed", action="store_true", help="Reset and seed the SQLite database")
    args = parser.parse_args()

    if args.list_scenarios:
        scenarios_dir = ROOT_DIR / "benchmarks" / "scenarios"
        patches = sorted(p.name for p in scenarios_dir.glob("*.patch")) if scenarios_dir.exists() else []
        print(json.dumps({"scenarios_dir": str(scenarios_dir), "patches": patches}, indent=2))
        return

    db.init_db(reset=True)
    summary = {
        "db_path": str(db.get_db_path()),
        "products": len(db.list_products()),
        "checkout_total": db.get_checkout_summary()["total_price"],
        "orders": len(db.list_orders()),
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
