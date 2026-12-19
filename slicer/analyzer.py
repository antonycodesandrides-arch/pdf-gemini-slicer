"""Analyze PDF structure: extract TOC/bookmark categories and estimate per-page sizes."""

from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple
from pypdf import PdfReader


@dataclass(frozen=True)
class CategorySpan:
    index: int
    title: str
    start_page: int  # 0-based inclusive
    end_page: int    # 0-based inclusive

    @property
    def page_count(self) -> int:
        return self.end_page - self.start_page + 1

    @property
    def page_range_1based(self) -> str:
        if self.start_page == self.end_page:
            return f"p. {self.start_page + 1}"
        return f"pp. {self.start_page + 1}-{self.end_page + 1}"


def _extract_top_level_bookmarks(reader: PdfReader) -> List[Tuple[str, int]]:
    """Extract top-level (title, 0-based page_index) entries from PDF outline."""
    results: List[Tuple[str, int]] = []
    try:
        outline = reader.outline
    except Exception:
        return results

    if not outline:
        return results

    for item in outline:
        if isinstance(item, list):
            # Nested sub-headings: keep top-level chapters as primary categories
            continue
        try:
            page_num = reader.get_destination_page_number(item)
            title = str(getattr(item, "title", "") or "").strip()
            if title and 0 <= page_num < len(reader.pages):
                results.append((title, page_num))
        except Exception:
            continue

    # Deduplicate same-page starts while preserving order
    deduped: List[Tuple[str, int]] = []
    seen_pages = set()
    for title, page_num in sorted(results, key=lambda x: x[1]):
        if page_num not in seen_pages:
            seen_pages.add(page_num)
            deduped.append((title, page_num))
    return deduped


def _fallback_heading_categories(reader: PdfReader, fallback_chunk_pages: int = 50) -> List[CategorySpan]:
    """Fallback when a PDF has no bookmarks: split into uniform page sections."""
    total = len(reader.pages)
    spans: List[CategorySpan] = []
    idx = 1
    for start in range(0, total, fallback_chunk_pages):
        end = min(total - 1, start + fallback_chunk_pages - 1)
        spans.append(CategorySpan(index=idx, title=f"Section_{idx:02d}", start_page=start, end_page=end))
        idx += 1
    return spans


def analyze_pdf(pdf_path: str | Path, fallback_chunk_pages: int = 50) -> Tuple[int, List[CategorySpan]]:
    """Return (total_pages, ordered CategorySpan list covering [0, total_pages - 1])."""
    reader = PdfReader(str(pdf_path))
    total = len(reader.pages)
    if total == 0:
        return 0, []

    bookmarks = _extract_top_level_bookmarks(reader)
    if not bookmarks:
        return total, _fallback_heading_categories(reader, fallback_chunk_pages=fallback_chunk_pages)

    spans: List[CategorySpan] = []
    idx = 1
    if bookmarks[0][1] > 0:
        spans.append(CategorySpan(index=idx, title="Front_Matter", start_page=0, end_page=bookmarks[0][1] - 1))
        idx += 1

    for i, (title, start_p) in enumerate(bookmarks):
        end_p = (bookmarks[i + 1][1] - 1) if i + 1 < len(bookmarks) else (total - 1)
        if end_p >= start_p:
            spans.append(CategorySpan(index=idx, title=title, start_page=start_p, end_page=end_p))
            idx += 1

    return total, spans
