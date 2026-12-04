# OCR Processing Engine

Code:
- `backend/app/processors/ocr/`: Tesseract, Pillow and numpy. No database access here.
- `backend/app/services/extraction/ocr_extraction.py`: stores the results.

## What gets OCR'd

| Document | Pages |
|---|---|
| JPG / JPEG / PNG | the single image (page 1) |
| TIFF | every frame. A multi-page TIFF keeps its page numbers 1..n |
| PDF | only pages the PDF text pass marked `needs_ocr`. Run [PDF extraction](pdf-extraction.md) first |

## Per page

1. **Decode** one page or frame at a time.
   - JPEGs decode directly to grayscale, at 1/2, 1/4 or 1/8 scale when huge.
   - PDF pages render at `OCR_DPI` (300).
   - Images larger than `OCR_MAX_IMAGE_PIXELS` are rejected (`image_too_large`).
2. **Quality check.** Problems are recorded, but they never block a page.

   | Issue | Meaning |
   |---|---|
   | `blank` | Nothing on the page. The page is stored as `empty` and Tesseract is not run |
   | `low_resolution` | Text is shorter than about 10 px, or the image is under 600 px |
   | `low_contrast`, `too_dark` | Faded print, or an under-exposed photo |
   | `blurry` | Edges are soft (out-of-focus photo) |
   | `noisy` | Salt-and-pepper specks |
   | `skewed` | Rotated by 1° or more |
   | `low_confidence` | Text was read, but mean confidence is below `OCR_LOW_CONFIDENCE` (60) |

3. **Preprocess:** grayscale → noise reduction (median filter) → contrast stretch (if needed) → deskew (±15°, projection profile) → resize so text lines are about 32 px tall → Otsu threshold.
4. **Recognise** with Tesseract (`--psm 3`). Line and paragraph breaks are kept. Confidence is the mean word confidence (0–100), weighted by word length.
5. **Classify** the result:

| `page_kind` | When |
|---|---|
| `text` | Words recognised with confidence ≥ `OCR_REJECT_CONFIDENCE` (20) |
| `empty` | The page is blank |
| `failed` | Decode error (`corrupted_image`), Tesseract error or no words (`unreadable_image`), confidence too low (`unreadable_image`), or timeout (`ocr_timeout`) |

A failed page is **never** an empty success. Its row has `page_kind = failed`, and the reason is stored in `file_metadata.ocr.page_details`.

## What is stored

- `extracted_texts`: one row per page, with `extraction_method = ocr`, `page_kind` and `ocr_confidence`. The text is searchable through `search_vector`.
- `documents.page_count`: number of frames, for images.
- `documents.file_metadata`:
  - `image` holds format, size, frames and DPI;
  - `ocr` holds engine version, page counts, mean confidence, low-confidence pages, and `page_details` for every page with a problem.
- `processing_history` (operation `ocr`):

| Result | status | error_message |
|---|---|---|
| All pages read | `succeeded` | — |
| Some pages failed | `succeeded` | `partial: 1 of 3 pages failed - page 2 ocr_timeout` |
| No page produced text | `failed` | `unreadable_image: ...` or `no_text_found: ...` |
| Whole file unusable | `failed` | `corrupted_image: ...`, `image_too_large: ...` or `ocr_unavailable: ...` |

When OCR fails, the document's status becomes `failed`. The exception is a PDF whose other pages have digital text: it stays usable.

Re-running replaces earlier OCR rows. Native PDF text rows are kept.

## Memory

Only one page image is in memory at a time. Huge images are scaled down to `OCR_MAX_WORKING_PIXELS` before processing. Statistics are computed on reduced copies or crops. Rows are written in batches of 10.

## Running it by hand

```bash
cd backend
python -m app.cli.ocr check                    # Tesseract installed? languages OK?
python -m app.cli.extract_pdf <document-id>    # PDFs only: find the scanned pages
python -m app.cli.ocr run <document-id>
```

Sample files are in `sample_data/invoices/images/` and `sample_data/invoices/pdf/`. To regenerate them: `python -m tests.ocr_samples ../sample_data/invoices/images`.

## Settings

| Variable | Default | |
|---|---|---|
| `TESSERACT_CMD` | `tesseract` | Binary path |
| `OCR_LANGUAGES` | `eng` | e.g. `eng+ben` (install `tesseract-ocr-ben` first) |
| `OCR_DPI` | 300 | PDF page render resolution |
| `OCR_TIMEOUT_SECONDS` | 120 | Per page |
| `OCR_PAGE_SEGMENTATION_MODE` | 3 | Tesseract `--psm` |
| `OCR_LOW_CONFIDENCE` / `OCR_REJECT_CONFIDENCE` | 60 / 20 | Flag / reject thresholds |
| `OCR_MAX_IMAGE_PIXELS` / `OCR_MAX_WORKING_PIXELS` | 150 M / 40 M | Reject / downscale limits |

## Not handled yet

- Pages rotated 90° or 180°. This needs Tesseract OSD (`tesseract-ocr-osd`). Deskew covers ±15° only.
- Tables are read as text lines. Turning them into structured data happens in the invoice-extraction phase.
