#!/usr/bin/env python3
"""Load curated Finance + Government Kaggle datasets into a fresh DuckDB file.

Target DB:  ~/.querydesk/fin_gov.duckdb
            (kept separate from ~/.querydesk/local_cache.duckdb so the
             app's existing "_local" engine is untouched)

Each file in a dataset becomes its own table:  <dataset_prefix>_<file_stem>

Prereqs:
    pip install kaggle duckdb sqlalchemy pandas

Kaggle auth (one-time, pick one):
    kaggle auth login                          # interactive OAuth
  OR
    export KAGGLE_API_TOKEN=...                # token from kaggle.com/settings/api
  OR
    ~/.kaggle/kaggle.json with {"username":..,"key":..}   # legacy

Usage:
    python scripts/load_kaggle_datasets.py            # load all curated datasets
    python scripts/load_kaggle_datasets.py --list     # show what's available
    python scripts/load_kaggle_datasets.py nyse happiness   # load only these
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text

DB_PATH = Path.home() / ".querydesk" / "fin_gov.duckdb"

# Curated, verified Finance + Government datasets on Kaggle.
# Each entry: short_key -> (slug, category, blurb, suggested_sample_questions)
DATASETS = {
    "nyse": {
        "slug": "dgawlik/nyse",
        "category": "finance",
        "title": "New York Stock Exchange",
        "note": "Daily prices (split-adjusted), fundamentals, securities. Great for time-series charts, YoY aggregation, sector joins.",
    },
    "stocks": {
        "slug": "jacksoncrow/stock-market-dataset",
        "category": "finance",
        "title": "Stock Market Dataset",
        "note": "Per-ticker ETF + stock CSVs. Good for multi-table exploration (many files).",
    },
    "income": {
        "slug": "wenruliu/adult-income-dataset",
        "category": "government",
        "title": "Adult Income (UCI Census)",
        "note": "Clean single CSV (~32k rows). Categorical demographics. Ideal for group-by, pie/bar charts, income prediction.",
    },
    "happiness": {
        "slug": "unsdsn/world-happiness",
        "category": "government",
        "title": "World Happiness Report (UN SDSN)",
        "note": "Small multi-year CSVs. Great for ranking, scatter (GDP vs happiness), correlation.",
    },
    "accidents": {
        "slug": "sobhanmoosavi/us-accidents",
        "category": "government",
        "title": "US Accidents (2016-2023)",
        "note": "Large (~7M rows) real US traffic-incident data. Use for heavy multi-state aggregation tests. Slow to download.",
    },
}

LOADABLE_EXTS = {".csv", ".parquet", ".pq", ".json", ".jsonl", ".xlsx", ".xls", ".tsv"}


def slugify(s: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]", "_", s)
    s = re.sub(r"_+", "_", s).strip("_").lower()
    return s or "data"


def read_tabular(path: Path) -> pd.DataFrame | None:
    ext = path.suffix.lower()
    if ext == ".csv":
        return pd.read_csv(path)
    if ext in (".parquet", ".pq"):
        return pd.read_parquet(path)
    if ext == ".json":
        return pd.read_json(path)
    if ext == ".jsonl":
        return pd.read_json(path, lines=True)
    if ext in (".xlsx", ".xls"):
        return pd.read_excel(path)
    if ext == ".tsv":
        return pd.read_csv(path, sep="\t")
    return None


def download_dataset(slug: str, dest: Path) -> None:
    from kaggle.api.kaggle_api import KaggleApi

    api = KaggleApi()
    api.authenticate()
    api.dataset_download_files(slug, path=str(dest), unzip=True)


def load_dataset_into_db(key: str, meta: dict, engine) -> dict:
    slug = meta["slug"]
    prefix = key  # short, stable table-name prefix
    result: dict = {"key": key, "slug": slug, "title": meta["title"], "category": meta["category"], "tables": []}

    with tempfile.TemporaryDirectory(prefix="qdesk_kaggle_") as tmpdir:
        tmp = Path(tmpdir)
        try:
            print(f"  ↓ downloading {slug} ...")
            download_dataset(slug, tmp)
        except Exception as e:
            result["error"] = f"download failed: {e}"
            print(f"  ✗ {result['error']}")
            return result

        files = sorted(f for f in tmp.rglob("*") if f.suffix.lower() in LOADABLE_EXTS)
        if not files:
            result["error"] = "no loadable tabular files found"
            print(f"  ✗ {result['error']}")
            return result

        for f in files:
            table = f"{prefix}_{slugify(f.stem)}"
            try:
                df = read_tabular(f)
                if df is None or len(df) == 0:
                    continue
                df.to_sql(table, engine, if_exists="replace", index=False)
                result["tables"].append({"table": table, "rows": len(df), "cols": list(df.columns), "source": f.name})
                print(f"  ✓ {table}: {len(df)} rows × {len(df.columns)} cols  ({f.name})")
            except Exception as e:
                result["tables"].append({"table": table, "error": str(e), "source": f.name})
                print(f"  ✗ {table}: {e}")

    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="Load Finance + Gov Kaggle datasets into ~/.querydesk/fin_gov.duckdb")
    ap.add_argument("keys", nargs="*", help="dataset keys to load (default: all)")
    ap.add_argument("--list", action="store_true", help="list curated datasets and exit")
    ap.add_argument("--db", default=str(DB_PATH), help=f"DuckDB path (default: {DB_PATH})")
    args = ap.parse_args()

    if args.list:
        print(f"Curated datasets -> {args.db}\n")
        for k, m in DATASETS.items():
            print(f"  {k:10} [{m['category']}]  {m['title']}")
            print(f"             slug: {m['slug']}")
            print(f"             {m['note']}\n")
        return 0

    keys = args.keys or list(DATASETS.keys())
    unknown = [k for k in keys if k not in DATASETS]
    if unknown:
        print(f"Unknown key(s): {unknown}. Run with --list to see options.", file=sys.stderr)
        return 2

    db = Path(args.db).expanduser()
    db.parent.mkdir(parents=True, exist_ok=True)
    print(f"Target DB: {db}\n")

    engine = create_engine(f"duckdb:///{db}")
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS _meta (key VARCHAR, value VARCHAR)"))
        conn.execute(text("DELETE FROM _meta WHERE key = 'datasets_loaded'"))
        conn.commit()

    summary = []
    for k in keys:
        meta = DATASETS[k]
        print(f"[{k}] {meta['title']}  ({meta['category']})")
        res = load_dataset_into_db(k, meta, engine)
        summary.append(res)
        print()

    with engine.connect() as conn:
        conn.execute(text("INSERT INTO _meta VALUES ('datasets_loaded', :v)"), {"v": ", ".join(keys)})
        conn.commit()

    total_tables = sum(len(r.get("tables", [])) for r in summary)
    ok_tables = sum(1 for r in summary for t in r.get("tables", []) if "rows" in t)
    print("=" * 60)
    print(f"Loaded {ok_tables} table(s) across {len(summary)} dataset(s).")
    print(f"\nConnect in QueryDesk sidebar → Add Connection:")
    print(f"  Dialect: DuckDB")
    print(f"  Path:    {db}")
    print("\nOr explore directly:")
    print(f"  python -c \"import duckdb; print(duckdb.connect('{db}').execute('SHOW TABLES').fetchall())\"")

    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
