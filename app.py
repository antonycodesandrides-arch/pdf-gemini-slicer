#!/usr/bin/env python3
"""Gradio all-in-one web UI for pdf-gemini-slicer with post-preview category filtering."""

from __future__ import annotations

import copy
from dataclasses import replace
import inspect
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Dict, List, Optional, Tuple
import zipfile

import gradio as gr

from slicer.analyzer import analyze_pdf
from slicer.manifest import write_manifests
from slicer.profiles import get_profile
from slicer.splitter import slice_pdf


DRIVE_ROOT = Path("/content/drive/MyDrive")

JUNK_TITLE_PATTERN = re.compile(
    r"^(cover|title\s*page|copyright|half\s*title|dedication|preface|foreword|"
    r"acknowledg?ments?|table\s*of\s*contents|contents|index|blank|front\s*matter)$",
    re.IGNORECASE,
)


def scan_drive_pdfs(limit: int = 100) -> List[str]:
    """Return sorted relative PDF paths found in Google Drive (MyDrive)."""
    if not DRIVE_ROOT.exists():
        return []
    found: List[str] = []
    for p in sorted(DRIVE_ROOT.rglob("*.pdf")):
        if any(part.startswith("sliced_output") for part in p.parts):
            continue
        try:
            found.append(str(p.relative_to(DRIVE_ROOT)))
        except ValueError:
            continue
        if len(found) >= limit:
            break
    return found


def refresh_drive_dropdown() -> gr.Dropdown:
    choices = scan_drive_pdfs()
    if choices:
        return gr.Dropdown(choices=choices, value=choices[0], interactive=True)
    return gr.Dropdown(choices=[], value=None, interactive=True)


def _resolve_input_pdf(
    drive_choice: Optional[str],
    uploaded_file: Optional[str],
) -> Tuple[Optional[Path], Optional[str]]:
    if uploaded_file:
        p = Path(uploaded_file)
        if p.exists():
            return p, None
    if drive_choice:
        p = DRIVE_ROOT / drive_choice
        if p.exists():
            return p, None
        return None, f"Drive PDF not found: {p}"
    return None, "Please pick a PDF from Google Drive or upload one first."


def _span_to_dict(span: Any, fallback_idx: int) -> Dict[str, Any]:
    """Normalize a Span object into a 1-based inclusive dictionary without off-by-one drift."""
    idx = int(getattr(span, "index", fallback_idx))
    title = str(getattr(span, "title", f"Category {idx}")).strip() or f"Category {idx}"
    pr = str(getattr(span, "page_range_1based", "")).strip()

    start_1 = getattr(span, "start_page_1based", None)
    end_1 = getattr(span, "end_page_1based", None)

    if start_1 is None and pr:
        nums = [int(x) for x in re.findall(r"\d+", pr)]
        if len(nums) >= 2:
            start_1, end_1 = nums[0], nums[-1]
        elif len(nums) == 1:
            start_1 = end_1 = nums[0]

    if start_1 is None and hasattr(span, "start_page"):
        sp = int(getattr(span, "start_page"))
        ep = int(getattr(span, "end_page", sp))
        if sp == 0:
            start_1, end_1 = 1, ep + 1
        else:
            start_1, end_1 = sp, ep

    start_1 = max(1, int(start_1 or 1))
    end_1 = max(start_1, int(end_1 or start_1))
    page_range = pr or (f"{start_1}" if start_1 == end_1 else f"{start_1}-{end_1}")
    page_count = int(getattr(span, "page_count", end_1 - start_1 + 1))

    return {
        "index": idx,
        "title": title,
        "start_page": start_1,
        "end_page": end_1,
        "page_range": page_range,
        "page_count": max(1, page_count),
    }


def _format_choice_label(item: Dict[str, Any]) -> str:
    return f"#{item['index']} | {item['title']} (pp. {item['page_range']} • {item['page_count']}p)"


def _parse_choice_index(choice_label: str) -> Optional[int]:
    m = re.match(r"^#(\d+)\s*\|", str(choice_label))
    return int(m.group(1)) if m else None


def _empty_state() -> Dict[str, Any]:
    return {"original_count": 0, "spans": []}


def preview_categories(
    drive_choice: Optional[str],
    uploaded_file: Optional[str],
    fallback_pages: int,
) -> Tuple[str, List[List[str]], gr.CheckboxGroup, Dict[str, Any]]:
    src_pdf, err = _resolve_input_pdf(drive_choice, uploaded_file)
    if err or src_pdf is None:
        return f"**Notice:** {err}", [], gr.CheckboxGroup(choices=[], value=[]), _empty_state()

    try:
        total, spans = analyze_pdf(src_pdf, fallback_chunk_pages=int(fallback_pages))
    except Exception as exc:
        return f"**Failed to analyze PDF:** {exc}", [], gr.CheckboxGroup(choices=[], value=[]), _empty_state()

    size_mb = src_pdf.stat().st_size / (1024 * 1024)
    spans_list = [_span_to_dict(s, i + 1) for i, s in enumerate(spans)]
    choices = [_format_choice_label(s) for s in spans_list]
    rows = [
        ["KEEP", str(s["index"]), s["title"], s["page_range"], str(s["page_count"])]
        for s in spans_list
    ]
    legit_pages = sum(s["page_count"] for s in spans_list)
    summary = (
        f"Analyzed **{src_pdf.name}** — **{size_mb:.2f} MB**, **{total} total pages** | "
        f"**{len(spans_list)}/{len(spans_list)} legit categories selected** (**{legit_pages} pages** to splice)."
    )
    state_obj = {"original_count": len(spans_list), "spans": spans_list}
    return summary, rows, gr.CheckboxGroup(choices=choices, value=choices, interactive=True), state_obj


def sync_selection_status(
    selected_labels: List[str],
    state_obj: Dict[str, Any],
) -> Tuple[str, List[List[str]]]:
    spans_list = (state_obj or {}).get("spans", [])
    if not spans_list:
        return "", []
    selected_set = {
        idx for lbl in (selected_labels or []) if (idx := _parse_choice_index(lbl)) is not None
    }
    rows = [
        [
            "KEEP" if s["index"] in selected_set else "DELETED",
            str(s["index"]),
            s["title"],
            s["page_range"],
            str(s["page_count"]),
        ]
        for s in spans_list
    ]
    legit_pages = sum(s["page_count"] for s in spans_list if s["index"] in selected_set)
    status = (
        f"Selection updated: **{len(selected_set)}/{len(spans_list)} legit categories** "
        f"(**{legit_pages} pages**) will be spliced."
    )
    return status, rows


def select_all_categories(
    state_obj: Dict[str, Any],
) -> Tuple[str, List[List[str]], gr.CheckboxGroup]:
    spans_list = (state_obj or {}).get("spans", [])
    if not spans_list:
        return "", [], gr.CheckboxGroup(choices=[], value=[])
    choices = [_format_choice_label(s) for s in spans_list]
    status, rows = sync_selection_status(choices, state_obj)
    return status, rows, gr.CheckboxGroup(choices=choices, value=choices)


def clear_all_categories(
    state_obj: Dict[str, Any],
) -> Tuple[str, List[List[str]], gr.CheckboxGroup]:
    spans_list = (state_obj or {}).get("spans", [])
    if not spans_list:
        return "", [], gr.CheckboxGroup(choices=[], value=[])
    choices = [_format_choice_label(s) for s in spans_list]
    status, rows = sync_selection_status([], state_obj)
    return status, rows, gr.CheckboxGroup(choices=choices, value=[])


def auto_filter_junk_categories(
    state_obj: Dict[str, Any],
) -> Tuple[str, List[List[str]], gr.CheckboxGroup]:
    """Uncheck 1-page cover/index/blank bookmark clutter automatically."""
    spans_list = (state_obj or {}).get("spans", [])
    if not spans_list:
        return "", [], gr.CheckboxGroup(choices=[], value=[])
    kept = [
        s
        for s in spans_list
        if not (s["page_count"] <= 1 and JUNK_TITLE_PATTERN.match(s["title"].strip()))
    ]
    if not kept:
        kept = spans_list
    choices = [_format_choice_label(s) for s in spans_list]
    kept_labels = [_format_choice_label(s) for s in kept]
    status, rows = sync_selection_status(kept_labels, state_obj)
    return status, rows, gr.CheckboxGroup(choices=choices, value=kept_labels)


def delete_unchecked_from_preview(
    selected_labels: List[str],
    state_obj: Dict[str, Any],
) -> Tuple[str, List[List[str]], gr.CheckboxGroup, Dict[str, Any]]:
    """Drop unchecked categories from the preview list while preserving original_count."""
    spans_list = (state_obj or {}).get("spans", [])
    original_count = int((state_obj or {}).get("original_count", len(spans_list)))
    if not spans_list:
        return "**Notice:** Preview categories first.", [], gr.CheckboxGroup(choices=[], value=[]), _empty_state()

    selected_set = {
        idx for lbl in (selected_labels or []) if (idx := _parse_choice_index(lbl)) is not None
    }
    kept_spans = [s for s in spans_list if s["index"] in selected_set]
    removed_now = len(spans_list) - len(kept_spans)
    total_removed = original_count - len(kept_spans)

    choices = [_format_choice_label(s) for s in kept_spans]
    rows = [
        ["KEEP", str(s["index"]), s["title"], s["page_range"], str(s["page_count"])]
        for s in kept_spans
    ]
    legit_pages = sum(s["page_count"] for s in kept_spans)
    status = (
        f"Deleted **{removed_now}** categor{'y' if removed_now == 1 else 'ies'} "
        f"({total_removed} total excluded). **{len(kept_spans)} legit categories** "
        f"(**{legit_pages} pages**) remain ready to splice."
    )
    new_state = {"original_count": original_count, "spans": kept_spans}
    return status, rows, gr.CheckboxGroup(choices=choices, value=choices), new_state


def _build_filtered_pdf_with_bookmarks(
    src_pdf: Path,
    kept_spans: List[Dict[str, Any]],
    temp_dir: Path,
) -> Tuple[Path, Dict[int, int]]:
    """
    Assemble a temporary PDF containing ONLY kept categories' pages with 1-level
    bookmarks, returning (filtered_pdf_path, new_1based_page -> original_1based_page).
    """
    filtered_pdf = temp_dir / src_pdf.name
    page_map: Dict[int, int] = {}

    try:
        import fitz  # PyMuPDF

        src_doc = fitz.open(str(src_pdf))
        out_doc = fitz.open()
        toc: List[List[Any]] = []
        new_page_1based = 1

        for span in kept_spans:
            s_idx = max(0, span["start_page"] - 1)
            e_idx = min(len(src_doc) - 1, span["end_page"] - 1)
            if e_idx < s_idx:
                continue
            toc.append([1, span["title"], new_page_1based])
            out_doc.insert_pdf(src_doc, from_page=s_idx, to_page=e_idx)
            for orig_0 in range(s_idx, e_idx + 1):
                page_map[new_page_1based] = orig_0 + 1
                new_page_1based += 1

        out_doc.set_toc(toc)
        out_doc.save(str(filtered_pdf))
        out_doc.close()
        src_doc.close()
        return filtered_pdf, page_map
    except ImportError:
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(str(src_pdf))
        writer = PdfWriter()
        new_page_1based = 1

        for span in kept_spans:
            s_idx = max(0, span["start_page"] - 1)
            e_idx = min(len(reader.pages) - 1, span["end_page"] - 1)
            if e_idx < s_idx:
                continue
            writer.add_outline_item(span["title"], new_page_1based - 1)
            for orig_0 in range(s_idx, e_idx + 1):
                writer.add_page(reader.pages[orig_0])
                page_map[new_page_1based] = orig_0 + 1
                new_page_1based += 1

        with open(filtered_pdf, "wb") as fh:
            writer.write(fh)
        return filtered_pdf, page_map


def run_slicer(
    drive_choice: Optional[str],
    uploaded_file: Optional[str],
    profile_key: str,
    custom_max_mb: float,
    output_folder_name: str,
    enable_compression: bool,
    fallback_pages: int,
    create_zip: bool,
    selected_labels: List[str],
    state_obj: Dict[str, Any],
) -> Tuple[str, List[List[str]], Optional[List[str]]]:
    src_pdf, err = _resolve_input_pdf(drive_choice, uploaded_file)
    if err or src_pdf is None:
        return f"**Error:** {err}", [], None

    spans_list = (state_obj or {}).get("spans", [])
    original_count = int((state_obj or {}).get("original_count", 0))

    if not spans_list and original_count == 0:
        try:
            _, raw_spans = analyze_pdf(src_pdf, fallback_chunk_pages=int(fallback_pages))
            spans_list = [_span_to_dict(s, i + 1) for i, s in enumerate(raw_spans)]
            original_count = len(spans_list)
            kept_spans = spans_list
        except Exception as exc:
            return f"**Failed to analyze PDF:** {exc}", [], None
    else:
        selected_set = {
            idx for lbl in (selected_labels or []) if (idx := _parse_choice_index(lbl)) is not None
        }
        kept_spans = [s for s in spans_list if s["index"] in selected_set]

    if not kept_spans:
        return "**No legit categories selected.** Check at least one category before slicing.", [], None

    override = float(custom_max_mb) if custom_max_mb and float(custom_max_mb) > 0 else None
    profile = get_profile(profile_key, max_mb_override=override)

    folder_clean = (output_folder_name or "sliced_output").strip().strip("/")
    if DRIVE_ROOT.exists():
        out_dir = DRIVE_ROOT / f"{folder_clean}_{profile.key}"
    else:
        out_dir = Path(tempfile.gettempdir()) / f"{folder_clean}_{profile.key}"

    out_dir.mkdir(parents=True, exist_ok=True)

    temp_dir = Path(tempfile.mkdtemp(prefix="slicer_filtered_"))
    try:
        is_unfiltered = (len(kept_spans) == original_count) and (original_count > 0)
        page_map: Dict[int, int] = {}

        if is_unfiltered:
            target_pdf = src_pdf
        else:
            target_pdf, page_map = _build_filtered_pdf_with_bookmarks(src_pdf, kept_spans, temp_dir)

        slice_kwargs: Dict[str, Any] = {
            "pdf_path": target_pdf,
            "out_dir": out_dir,
            "profile": profile,
            "enable_compression": bool(enable_compression),
            "fallback_chunk_pages": int(fallback_pages),
        }
        sig = inspect.signature(slice_pdf)
        if "selected_categories" in sig.parameters:
            slice_kwargs["selected_categories"] = [s["title"] for s in kept_spans]

        parts = slice_pdf(**slice_kwargs)
        if page_map:
            remapped_parts = []
            for p in parts:
                updates = {}
                if hasattr(p, "start_page") and p.start_page in page_map:
                    updates["start_page"] = page_map[p.start_page]
                if hasattr(p, "end_page") and p.end_page in page_map:
                    updates["end_page"] = page_map[p.end_page]
                remapped_parts.append(replace(p, **updates) if updates else p)
            parts = remapped_parts

        manifests = write_manifests(parts, out_dir)
    except Exception as exc:
        return f"**Slicing failed:** {exc}", [], None
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    rows: List[List[str]] = []
    for p in parts:
        prange = f"p. {p.start_page}" if p.start_page == p.end_page else f"pp. {p.start_page}-{p.end_page}"
        rows.append([
            p.filename,
            p.category,
            prange,
            f"{p.raw_bytes / (1024 * 1024):.2f} MB",
            f"{p.final_bytes / (1024 * 1024):.2f} MB",
            p.compression_used,
            p.gemini_access_location,
            "PASS" if p.within_limit else "OVER_LIMIT",
        ])

    downloads = [str(manifests["md"]), str(manifests["csv"]), str(manifests["json"])]
    if create_zip:
        zip_path = out_dir.parent / f"{out_dir.name}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(out_dir.iterdir()):
                if item.is_file():
                    zf.write(item, item.name)
        downloads.append(str(zip_path))

    total_pages = sum(p.page_count for p in parts)
    passed = sum(1 for p in parts if p.within_limit)
    summary = (
        f"Done! Spliced **{len(kept_spans)} legit categor{'y' if len(kept_spans) == 1 else 'ies'}** into "
        f"**{len(parts)} PDF(s)** ({passed}/{len(parts)} within `{profile.access_location}`), "
        f"**{total_pages} pages conserved**.\n\n"
        f"Saved directly to: `{out_dir}`"
    )
    return summary, rows, downloads


def build_ui() -> gr.Blocks:
    drive_choices = scan_drive_pdfs()
    with gr.Blocks(title="pdf-gemini-slicer") as demo:
        spans_state = gr.State(_empty_state())

        gr.Markdown(
            "# pdf-gemini-slicer\n"
            "Pick a large PDF from **Google Drive** or upload one directly, preview its detected categories, "
            "**delete any unwanted/junk categories**, and splice **only the legit ones** under your chosen Gemini profile."
        )

        with gr.Row():
            with gr.Column(scale=1):
                gr.Markdown("### 1. Source PDF")
                drive_dropdown = gr.Dropdown(
                    label="Pick PDF from Google Drive (MyDrive)",
                    choices=drive_choices,
                    value=drive_choices[0] if drive_choices else None,
                    allow_custom_value=True,
                )
                refresh_btn = gr.Button("Refresh Drive PDF List", size="sm")
                uploaded_pdf = gr.File(
                    label="Or Upload PDF Directly (auto-previews when ready)",
                    file_types=[".pdf"],
                    type="filepath",
                )

            with gr.Column(scale=1):
                gr.Markdown("### 2. Gemini Target Profile")
                profile_dd = gr.Dropdown(
                    label="Target Profile",
                    choices=[
                        ("Drive (< 10 MB)", "drive"),
                        ("Chat — Visual / Images (< 35 MB)", "chat_visual"),
                        ("Chat — General (< 100 MB)", "chat_general"),
                    ],
                    value="drive",
                )
                custom_max_mb = gr.Number(
                    label="Custom Max MB Override (0 = use profile default)",
                    value=0,
                    precision=1,
                )
                out_folder = gr.Textbox(
                    label="Output Folder Name (saved in MyDrive)",
                    value="sliced_output",
                )
                with gr.Row():
                    enable_comp = gr.Checkbox(label="Use qpdf / Ghostscript compression", value=True)
                    create_zip = gr.Checkbox(label="Also bundle output as ZIP", value=False)
                fallback_pages = gr.Slider(
                    label="Fallback Chunk Size (pages, if PDF has no bookmarks)",
                    minimum=10,
                    maximum=200,
                    step=10,
                    value=50,
                )

        with gr.Row():
            preview_btn = gr.Button("Preview Categories", variant="secondary")
            slice_btn = gr.Button("Slice & Compress Legit Categories", variant="primary")

        status_md = gr.Markdown("")

        gr.Markdown("### 3. Category Preview & Filter (Uncheck or Delete Junk Categories)")
        with gr.Row():
            sel_all_btn = gr.Button("Select All", size="sm")
            clear_all_btn = gr.Button("Clear All", size="sm")
            auto_junk_btn = gr.Button("Auto-Remove Junk (≤1p / Index)", size="sm")
            del_unchecked_btn = gr.Button("Delete Unchecked from Preview", variant="stop", size="sm")

        category_selector = gr.CheckboxGroup(
            label="Legit Categories to Splice (uncheck any category you want to exclude)",
            choices=[],
            value=[],
        )

        preview_table = gr.Dataframe(
            headers=["Action", "#", "Category", "Page Range", "Pages"],
            datatype=["str", "str", "str", "str", "str"],
            interactive=False,
        )

        gr.Markdown("### 4. Output Manifest (Gemini Access Location)")
        manifest_table = gr.Dataframe(
            headers=[
                "Output File",
                "Category",
                "Pages",
                "Raw Size",
                "Final Size",
                "Compression",
                "Gemini Access Location",
                "Status",
            ],
            datatype=["str"] * 8,
            interactive=False,
        )
        download_files = gr.File(label="Manifests & Optional ZIP", file_count="multiple")

        refresh_btn.click(fn=refresh_drive_dropdown, inputs=[], outputs=[drive_dropdown])

        uploaded_pdf.upload(
            fn=preview_categories,
            inputs=[drive_dropdown, uploaded_pdf, fallback_pages],
            outputs=[status_md, preview_table, category_selector, spans_state],
        )

        preview_btn.click(
            fn=preview_categories,
            inputs=[drive_dropdown, uploaded_pdf, fallback_pages],
            outputs=[status_md, preview_table, category_selector, spans_state],
        )

        category_selector.change(
            fn=sync_selection_status,
            inputs=[category_selector, spans_state],
            outputs=[status_md, preview_table],
        )

        sel_all_btn.click(
            fn=select_all_categories,
            inputs=[spans_state],
            outputs=[status_md, preview_table, category_selector],
        )

        clear_all_btn.click(
            fn=clear_all_categories,
            inputs=[spans_state],
            outputs=[status_md, preview_table, category_selector],
        )

        auto_junk_btn.click(
            fn=auto_filter_junk_categories,
            inputs=[spans_state],
            outputs=[status_md, preview_table, category_selector],
        )

        del_unchecked_btn.click(
            fn=delete_unchecked_from_preview,
            inputs=[category_selector, spans_state],
            outputs=[status_md, preview_table, category_selector, spans_state],
        )

        slice_btn.click(
            fn=run_slicer,
            inputs=[
                drive_dropdown,
                uploaded_pdf,
                profile_dd,
                custom_max_mb,
                out_folder,
                enable_comp,
                fallback_pages,
                create_zip,
                category_selector,
                spans_state,
            ],
            outputs=[status_md, manifest_table, download_files],
        )

    return demo


if __name__ == "__main__":
    in_colab = bool(os.environ.get("COLAB_RELEASE_TAG")) or Path("/content").exists()
    app = build_ui()
    app.queue()
    app.launch(
    share=in_colab,
    debug=True,
    allowed_paths=[str(DRIVE_ROOT), tempfile.gettempdir()],
)
