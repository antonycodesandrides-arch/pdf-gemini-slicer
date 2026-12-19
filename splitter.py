"""Category-first PDF splitter with optional qpdf/Ghostscript compression and strict size ceiling."""

from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import List, Optional
from pypdf import PdfReader, PdfWriter

from .analyzer import CategorySpan, analyze_pdf
from .profiles import TargetProfile, classify_gemini_location


@dataclass(frozen=True)
class SplitPart:
    filename: str
    filepath: str
    category: str
    start_page: int       # 1-based inclusive
    end_page: int         # 1-based inclusive
    page_count: int
    raw_bytes: int
    final_bytes: int
    compression_used: str
    target_profile: str
    gemini_access_location: str
    within_limit: bool


def _slugify(text: str, max_len: int = 36) -> str:
    clean = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return (clean or "Section")[:max_len]


def _write_page_range(reader: PdfReader, start_idx: int, end_idx: int, dest: Path) -> int:
    writer = PdfWriter()
    for p in range(start_idx, end_idx + 1):
        writer.add_page(reader.pages[p])
    with open(dest, "wb") as f:
        writer.write(f)
    return dest.stat().st_size


def _try_qpdf_optimize(src: Path, dst: Path) -> Optional[int]:
    if not shutil.which("qpdf"):
        return None
    cmd = ["qpdf", "--object-streams=generate", "--compress-streams=y", "--recompress-flate", str(src), str(dst)]
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if res.returncode in (0, 3) and dst.exists() and dst.stat().st_size > 0:
        return dst.stat().st_size
    return None


def _try_gs_compress(src: Path, dst: Path, preset: str) -> Optional[int]:
    gs_bin = shutil.which("gs") or shutil.which("gswin64c")
    if not gs_bin:
        return None
    cmd = [
        gs_bin,
        "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.4",
        f"-dPDFSETTINGS={preset}",
        "-dNOPAUSE",
        "-dQUIET",
        "-dBATCH",
        f"-sOutputFile={dst}",
        str(src),
    ]
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if res.returncode == 0 and dst.exists() and dst.stat().st_size > 0:
        return dst.stat().st_size
    return None


def _compress_to_target(src: Path, target_bytes: int, presets: tuple[str, ...]) -> tuple[Path, int, str]:
    """Try lossless qpdf first, then Ghostscript presets only if still above target_bytes."""
    best_path = src
    best_size = src.stat().st_size
    method = "none"

    if best_size <= target_bytes:
        return best_path, best_size, method

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)

        qpdf_out = tmp / "qpdf.pdf"
        q_size = _try_qpdf_optimize(src, qpdf_out)
        if q_size is not None and q_size < best_size:
            shutil.copy2(qpdf_out, src)
            best_size = q_size
            method = "qpdf_lossless"
            if best_size <= target_bytes:
                return best_path, best_size, method

        for preset in presets:
            gs_out = tmp / f"gs_{preset.strip('/')}.pdf"
            g_size = _try_gs_compress(src, gs_out, preset)
            if g_size is not None and g_size < best_size:
                shutil.copy2(gs_out, src)
                best_size = g_size
                method = f"ghostscript:{preset}"
                if best_size <= target_bytes:
                    return best_path, best_size, method

    return best_path, best_size, method


def _split_span_recursively(
    reader: PdfReader,
    span: CategorySpan,
    profile: TargetProfile,
    out_dir: Path,
    enable_compression: bool,
    file_counter: List[int],
    part_counter: List[int],
) -> List[SplitPart]:
    """Write a span; compress if over cap; bisect page range if still over cap and >1 page."""
    file_counter[0] += 1
    part_num = part_counter[0]
    slug = _slugify(span.title)
    suffix = f"_Part{part_num}" if part_num > 1 else ""
    temp_name = f"{file_counter[0]:02d}_{slug}{suffix}.pdf"
    dest = out_dir / temp_name

    raw_size = _write_page_range(reader, span.start_page, span.end_page, dest)
    final_size = raw_size
    method = "none"

    if final_size > profile.max_bytes and enable_compression:
        _, final_size, method = _compress_to_target(dest, profile.max_bytes, profile.gs_presets)

    # If still over target and splittable (>1 page), bisect and recurse
    if final_size > profile.max_bytes and span.page_count > 1:
        dest.unlink(missing_ok=True)
        file_counter[0] -= 1
        mid = (span.start_page + span.end_page) // 2
        left = CategorySpan(span.index, span.title, span.start_page, mid)
        right = CategorySpan(span.index, span.title, mid + 1, span.end_page)

        left_parts = _split_span_recursively(
            reader, left, profile, out_dir, enable_compression, file_counter, part_counter
        )
        part_counter[0] += 1
        right_parts = _split_span_recursively(
            reader, right, profile, out_dir, enable_compression, file_counter, part_counter
        )
        return left_parts + right_parts

    return [
        SplitPart(
            filename=dest.name,
            filepath=str(dest),
            category=span.title,
            start_page=span.start_page + 1,
            end_page=span.end_page + 1,
            page_count=span.page_count,
            raw_bytes=raw_size,
            final_bytes=final_size,
            compression_used=method,
            target_profile=profile.access_location,
            gemini_access_location=classify_gemini_location(final_size),
            within_limit=final_size <= profile.max_bytes,
        )
    ]


def slice_pdf(
    pdf_path: str | Path,
    out_dir: str | Path,
    profile: TargetProfile,
    enable_compression: bool = True,
    fallback_chunk_pages: int = 50,
) -> List[SplitPart]:
    """Analyze, split by category, compress if needed, and return SplitPart manifest items."""
    pdf_path = Path(pdf_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    _, spans = analyze_pdf(pdf_path, fallback_chunk_pages=fallback_chunk_pages)
    reader = PdfReader(str(pdf_path))

    parts: List[SplitPart] = []
    file_counter = [0]
    for span in spans:
        part_counter = [1]
        parts.extend(
            _split_span_recursively(
                reader=reader,
                span=span,
                profile=profile,
                out_dir=out_dir,
                enable_compression=enable_compression,
                file_counter=file_counter,
                part_counter=part_counter,
            )
        )
    return parts
