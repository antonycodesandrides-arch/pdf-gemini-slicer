# pdf-gemini-slicer

Split and adaptively compress large PDFs (including 1 GB+ textbooks and notes) into categorized sections sized to fit specific **Gemini upload/access tiers**, complete with a verified CSV/JSON/Markdown manifest showing **where Gemini can read each output PDF**.

## Supported Gemini Target Profiles

| Profile Key | Max File Size | Gemini Access Location Column | Use Case |
| --- | ---: | --- | --- |
| `drive` | `10 MB` | `Drive (< 10 MB)` | Strict Google Drive sync & direct Drive reading |
| `chat_visual` | `35 MB` | `Chat — Visual/Images (< 35 MB)` | Image-heavy PDFs, radiology plates, page-as-image reading |
| `chat_general` | `100 MB` | `Chat — General (< 100 MB)` | Standard PDF reading directly inside chat |
| `custom` | User-defined | `Custom (< N MB)` | Override with `--max-mb <float>` |

## Quickstart

```bash
pip install -r requirements.txt
# Optional CLI compressors (recommended for 1 GB+ PDFs):
# macOS: brew install qpdf ghostscript
# Ubuntu/Debian: sudo apt install qpdf ghostscript

# Split into Drive-safe (< 10 MB) chunks with manifest
python cli.py textbook.pdf --profile drive --out ./output_drive

# Split into Chat-general (< 100 MB) chunks
python cli.py textbook.pdf --profile chat_general --out ./output_chat

# Custom size cap (e.g. 30 MB)
python cli.py textbook.pdf --profile chat_visual --max-mb 30 --out ./output_visual
```

## Running the Mathematical Invariant Tests

```bash
python -m unittest discover -s tests -v
```

Verifies:
1. **Page conservation:** `sum(pages_out) == pages_in` with zero skipped or duplicated pages.
2. **Strict size ceiling:** every generated PDF satisfies `size_bytes <= target_mb * 1024 * 1024`.
3. **Integrity:** every output PDF reopens cleanly in `pypdf`.
4. **Manifest accuracy:** `gemini_access_location` matches the target profile and actual file size.
