"""Mathematical invariant tests for pdf-gemini-slicer."""

import csv
import json
from pathlib import Path
import tempfile
import unittest
from pypdf import PdfReader
from reportlab.pdfgen import canvas

from slicer.profiles import get_profile, classify_gemini_location
from slicer.analyzer import analyze_pdf
from slicer.splitter import slice_pdf
from slicer.manifest import write_manifests


def build_bookmarked_sample_pdf(dest: Path) -> int:
    """Create a 12-page PDF with 3 top-level bookmark chapters."""
    c = canvas.Canvas(str(dest))
    chapters = [
        ("Cardiology", 4),
        ("Respiratory", 4),
        ("Neurology", 4),
    ]
    page_idx = 0
    for title, count in chapters:
        for i in range(count):
            if i == 0:
                c.bookmarkPage(title)
                c.addOutlineEntry(title, title, level=0)
            c.setFont("Helvetica-Bold", 16)
            c.drawString(72, 760, f"{title} — Page {i + 1}")
            c.setFont("Helvetica", 10)
            # Add enough repeatable text payload so multi-page chunks exceed tiny test caps
            for line in range(45):
                c.drawString(72, 730 - line * 14, f"[{title} p.{i+1} line {line}] High-yield INI-CET clinical mechanism and 50/50 discriminator note.")
            c.showPage()
            page_idx += 1
    c.save()
    return page_idx


class TestPdfGeminiSlicerInvariants(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.sample_pdf = self.tmp / "sample_textbook.pdf"
        self.total_pages = build_bookmarked_sample_pdf(self.sample_pdf)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_bookmark_category_extraction(self) -> None:
        total, spans = analyze_pdf(self.sample_pdf)
        self.assertEqual(total, 12)
        self.assertEqual([s.title for s in spans], ["Cardiology", "Respiratory", "Neurology"])
        self.assertEqual([(s.start_page, s.end_page) for s in spans], [(0, 3), (4, 7), (8, 11)])

    def test_drive_profile_page_conservation_and_integrity(self) -> None:
        profile = get_profile("drive")
        out_dir = self.tmp / "out_drive"
        parts = slice_pdf(self.sample_pdf, out_dir, profile=profile)

        # Invariant 1: Exact page conservation (no skipped or duplicated pages)
        self.assertEqual(sum(p.page_count for p in parts), self.total_pages)
        covered = []
        for p in parts:
            covered.extend(range(p.start_page, p.end_page + 1))
        self.assertEqual(covered, list(range(1, self.total_pages + 1)))

        # Invariant 2: Strict size ceiling + valid readable PDF
        for p in parts:
            actual_bytes = Path(p.filepath).stat().st_size
            self.assertEqual(actual_bytes, p.final_bytes)
            self.assertLessEqual(actual_bytes, profile.max_bytes)
            self.assertTrue(p.within_limit)
            reopened = PdfReader(p.filepath)
            self.assertEqual(len(reopened.pages), p.page_count)
            self.assertIn("Drive (< 10 MB)", p.gemini_access_location)

    def test_forced_bisection_under_tiny_size_cap(self) -> None:
        # First measure one 4-page chapter, then set cap to 75% of that chapter size to force bisection
        baseline = slice_pdf(self.sample_pdf, self.tmp / "out_base", profile=get_profile("drive"), enable_compression=False)
        cap_mb = (max(p.final_bytes for p in baseline) * 0.75) / (1024 * 1024)
        profile = get_profile("drive", max_mb_override=cap_mb)
        out_dir = self.tmp / "out_tiny"
        parts = slice_pdf(self.sample_pdf, out_dir, profile=profile, enable_compression=False)

        # Should bisect chapters into more than 3 parts while still conserving all 12 pages
        self.assertGreater(len(parts), 3)
        self.assertEqual(sum(p.page_count for p in parts), self.total_pages)
        for p in parts:
            self.assertTrue(p.within_limit, f"{p.filename} exceeded cap: {p.final_bytes} > {profile.max_bytes}")

    def test_manifest_outputs_and_tier_classification(self) -> None:
        profile = get_profile("chat_general")
        out_dir = self.tmp / "out_manifest"
        parts = slice_pdf(self.sample_pdf, out_dir, profile=profile)
        paths = write_manifests(parts, out_dir)

        self.assertTrue(paths["json"].exists())
        self.assertTrue(paths["csv"].exists())
        self.assertTrue(paths["md"].exists())

        data = json.loads(paths["json"].read_text(encoding="utf-8"))
        self.assertEqual(len(data), len(parts))

        with open(paths["csv"], newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), len(parts))
        self.assertIn("gemini_access_location", rows[0])

        # Verify tier boundaries
        self.assertIn("Drive", classify_gemini_location(9 * 1024 * 1024))
        self.assertIn("Visual", classify_gemini_location(25 * 1024 * 1024))
        self.assertIn("General", classify_gemini_location(80 * 1024 * 1024))
        self.assertIn("Exceeds", classify_gemini_location(120 * 1024 * 1024))


if __name__ == "__main__":
    unittest.main()
