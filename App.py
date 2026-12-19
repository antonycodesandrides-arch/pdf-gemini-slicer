#!/usr/bin/env python3
"""Gradio all-in-one web UI for pdf-gemini-slicer."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
from typing import List, Optional, Tuple
import zipfile

import gradio as gr

from slicer.analyzer import analyze_pdf
from slicer.manifest import write_manifests
from slicer.profiles import get_profile
from slicer.splitter import slice_pdf


DRIVE_ROOT = Path("/content/drive/MyDrive")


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
    return None, "Please pick a PDF from Google Drive or upload one."


def preview_categories(
    drive_choice: Optional[str],
    uploaded_file: Optional[str],
    fallback_pages: int,
) -> Tuple[str, List[List[str]]]:
    src_pdf, err = _resolve_input_pdf(drive_choice, uploaded_file)
    if err or src_pdf is None:
        return f"Error: {err}", []

    try:
        total, spans = analyze_pdf(src_pdf, fallback_chunk_pages=int(fallback_pages))
    except Exception as exc:
        return f"Failed to analyze PDF: {exc}", []

    size_mb = src_pdf.stat().st_size / (1024 * 1024)
    rows = [[str(s.index), s.title, s.page_range_1based, str(s.page_count)] for s in spans]
    summary = (
        f"Analyzed **{src_pdf.name}** — **{size_mb:.2f} MB**, **{total} pages**, "
        f"**{len(spans)} detected categories**."
    )
    return summary, rows


def run_slicer(
    drive_choice: Optional[str],
    uploaded_file: Optional[str],
    profile_key: str,
    custom_max_mb: float,
    output_folder_name: str,
    enable_compression: bool,
    fallback_pages: int,
    create_zip: bool,
) -> Tuple[str, List[List[str]], List[str]]:
    src_pdf, err = _resolve_input_pdf(drive_choice, uploaded_file)
    if err or src_pdf is None:
        return f"Error: {err}", [], []

    override = float(custom_max_mb) if custom_max_mb and float(custom_max_mb) > 0 else None
    profile = get_profile(profile_key, max_mb_override=override)

    folder_clean = (output_folder_name or "sliced_output").strip().strip("/")
    if DRIVE_ROOT.exists():
        out_dir = DRIVE_ROOT / f"{folder_clean}_{profile.key}"
    else:
        out_dir = Path(tempfile.gettempdir()) / f"{folder_clean}_{profile.key}"

    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        parts = slice_pdf(
            pdf_path=src_pdf,
            out_dir=out_dir,
            profile=profile,
            enable_compression=bool(enable_compression),
            fallback_chunk_pages=int(fallback_pages),
        )
        manifests = write_manifests(parts, out_dir)
    except Exception as exc:
        return f"Slicing failed: {exc}", [], []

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
        f"Done! Created **{len(parts)} PDF(s)** ({passed}/{len(parts)} within `{profile.access_location}`), "
        f"**{total_pages} pages conserved**.\n\n"
        f"Saved directly to: `{out_dir}`"
    )
    return summary, rows, downloads


def build_ui() -> gr.Blocks:
    drive_choices = scan_drive_pdfs()
    with gr.Blocks(title="pdf-gemini-slicer") as demo:
        gr.Markdown(
            "# pdf-gemini-slicer\n"
            "Pick a large PDF from **Google Drive** or upload one directly, preview its detected categories, "
            "compress/split it under your chosen **Gemini access tier**, and inspect the verified manifest table."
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
                    label="Or Upload PDF Directly (optional)",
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
            slice_btn = gr.Button("Slice & Compress PDF", variant="primary")

        status_md = gr.Markdown("")

        gr.Markdown("### Category Preview")
        preview_table = gr.Dataframe(
            headers=["#", "Category", "Page Range", "Pages"],
            datatype=["str", "str", "str", "str"],
            interactive=False,
        )

        gr.Markdown("### Output Manifest (Gemini Access Location)")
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
        preview_btn.click(
            fn=preview_categories,
            inputs=[drive_dropdown, uploaded_pdf, fallback_pages],
            outputs=[status_md, preview_table],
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
            ],
            outputs=[status_md, manifest_table, download_files],
        )

    return demo


if __name__ == "__main__":
    in_colab = bool(os.environ.get("COLAB_RELEASE_TAG")) or Path("/content").exists()
    app = build_ui()
    app.launch(share=in_colab, debug=False)
