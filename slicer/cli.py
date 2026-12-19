#!/usr/bin/env python3
"""CLI entrypoint for pdf-gemini-slicer."""

import argparse
from pathlib import Path
from slicer.profiles import PROFILES, get_profile
from slicer.splitter import slice_pdf
from slicer.manifest import write_manifests


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Split and compress large PDFs into categorized chunks for Gemini upload tiers."
    )
    parser.add_argument("input_pdf", type=Path, help="Path to source PDF")
    parser.add_argument(
        "--profile",
        choices=sorted(PROFILES.keys()),
        default="drive",
        help="Target Gemini size profile (default: drive = 10 MB)",
    )
    parser.add_argument(
        "--max-mb",
        type=float,
        default=None,
        help="Optional custom size cap in MB (overrides profile default)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("./sliced_output"),
        help="Output directory for split PDFs and manifests",
    )
    parser.add_argument(
        "--no-compress",
        action="store_true",
        help="Skip qpdf/Ghostscript compression and split purely by page bisection",
    )
    parser.add_argument(
        "--fallback-pages",
        type=int,
        default=50,
        help="Chunk size in pages when input PDF has no bookmarks (default: 50)",
    )
    args = parser.parse_args()

    profile = get_profile(args.profile, max_mb_override=args.max_mb)
    parts = slice_pdf(
        pdf_path=args.input_pdf,
        out_dir=args.out,
        profile=profile,
        enable_compression=not args.no_compress,
        fallback_chunk_pages=args.fallback_pages,
    )
    manifests = write_manifests(parts, args.out)

    print(f"Generated {len(parts)} PDF part(s) for target: {profile.access_location}")
    for p in parts:
        mb = p.final_bytes / (1024 * 1024)
        flag = "PASS" if p.within_limit else "OVER_LIMIT"
        print(f"  [{flag}] {p.filename} ({p.category}, pp. {p.start_page}-{p.end_page}) -> {mb:.3f} MB | {p.gemini_access_location}")
    print(f"Manifests saved: {manifests['md']}, {manifests['csv']}, {manifests['json']}")


if __name__ == "__main__":
    main()
