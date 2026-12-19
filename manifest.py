"""Export CSV, JSON, and Markdown manifests with the Gemini Access Location column."""

import csv
import json
from dataclasses import asdict
from pathlib import Path
from typing import List, Dict

from .splitter import SplitPart


def _fmt_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.3f} MB"


def write_manifests(parts: List[SplitPart], out_dir: str | Path) -> Dict[str, Path]:
    """Write manifest.csv, manifest.json, and manifest.md into out_dir."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    json_path = out / "manifest.json"
    csv_path = out / "manifest.csv"
    md_path = out / "manifest.md"

    # 1. JSON
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump([asdict(p) for p in parts], f, indent=2)

    # 2. CSV
    fieldnames = [
        "filename",
        "category",
        "start_page",
        "end_page",
        "page_count",
        "raw_bytes",
        "final_bytes",
        "compression_used",
        "target_profile",
        "gemini_access_location",
        "within_limit",
    ]
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for p in parts:
            row = asdict(p)
            row.pop("filepath", None)
            writer.writerow(row)

    # 3. Markdown Table
    lines = [
        "# PDF Gemini Slicer Manifest",
        "",
        "| Output File | Category | Pages | Raw Size | Final Size | Compression | Readable From / Gemini Access Location | Status |",
        "| --- | --- | --- | ---: | ---: | --- | --- | --- |",
    ]
    for p in parts:
        prange = f"p. {p.start_page}" if p.start_page == p.end_page else f"pp. {p.start_page}-{p.end_page}"
        status = "PASS" if p.within_limit else "OVER_LIMIT"
        lines.append(
            f"| `{p.filename}` | {p.category} | {prange} | {_fmt_mb(p.raw_bytes)} | "
            f"{_fmt_mb(p.final_bytes)} | `{p.compression_used}` | {p.gemini_access_location} | {status} |"
        )
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return {"json": json_path, "csv": csv_path, "md": md_path}
