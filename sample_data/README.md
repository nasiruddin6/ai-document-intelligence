# Sample Data

Synthetic documents for demos, manual testing, and evaluating extraction accuracy.

| Folder | Contents |
|--------|----------|
| `invoices/pdf/` | Synthetic invoice PDFs, both text-based and scanned |
| `invoices/images/` | Synthetic invoice images for OCR: clean, photo (JPG), skewed, noisy, faded, low-res, 3-page TIFF, blank, unreadable static, corrupted. Regenerate with `cd backend && python -m tests.ocr_samples ../sample_data/invoices/images` |
| `spreadsheets/` | XLSX, XLS and CSV test files: single/multi-sheet, merged cells, blank rows/columns, legacy XLS, 4 CSV delimiters, European numbers, missing values, Windows-1252 and UTF-16 encodings, malformed and invalid files, 50 000 rows. Regenerate with `cd backend && python -m tests.spreadsheet_samples ../sample_data/spreadsheets` |
| `pdf-tests/` | One PDF per extraction scenario: digital, scanned, empty, mixed, password-protected (`test123`), corrupted, 1000 pages. Regenerate with `cd backend && python -m tests.pdf_samples ../sample_data/pdf-tests` |
| `expected/` | Hand-verified expected extraction results (JSON) for each sample |

**Rules**
- **Synthetic data only.** Never commit real invoices, customer data, or personal information.
- Name files so the PDF and its comparison counterpart are easy to pair, for example `inv-001.pdf` with `inv-001.xlsx`, and `inv-001.json` in `expected/`.
- Keep files small (< 2 MB) so the repository stays light.
