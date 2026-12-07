# Spreadsheet Processing Engine

Code:
- `backend/app/processors/spreadsheet/`: readers, value rules and the normaliser. No database access here.
- `backend/app/services/extraction/spreadsheet_extraction.py`: stores the results.

## Formats

| Format | Library | Notes |
|---|---|---|
| XLSX | openpyxl, read-only streaming mode | Merged ranges and formula facts are read from the sheet XML |
| XLS (legacy) | xlrd, one sheet loaded at a time | Number formats via `formatting_info` |
| CSV | pandas C parser, read in chunks | Encoding and delimiter are detected automatically |

Every sheet is processed, hidden ones included. The sheet state (`visible`, `hidden` or `veryHidden`) is recorded. Chart sheets have no cells and are skipped with a warning. A CSV becomes a single sheet named after the uploaded file.

## From cells to structured data

Each sheet is read in **two streaming passes**, so a large file never sits in memory:

1. **Analyse.** Find the used columns and the header row, and collect per-column statistics.
2. **Normalise.** Convert each data row to `{column_key: value}` and store it.

| Topic | Rule |
|---|---|
| Header | The first row (among the first 10) whose cells are text labels. Rows above it, such as titles, are kept as `preamble`. With no header, columns are named `column_a`, `column_b`, … |
| Column keys | Built from the header: `"Price (EUR)"` → `price_eur`. Duplicates get `_2`, and blank headers become `column_<letter>` |
| Empty rows / columns | Skipped, then counted (`empty_rows_skipped`) and listed (`empty_columns_skipped`) |
| Merged cells | Vertical merges are copied down. Merged header cells are copied across, so each column has a name. Merged data cells keep the value in the first column only, so amounts are never duplicated |
| Row / column info | `spreadsheet_rows.row_number` is the original row. Every column records its `letter`, its `index` and its original `header` |
| Missing values | Blank, `N/A`, `NA`, `null`, `None`, `-`, `—` and `#N/A` become `null`. Each column has a `missing` count |
| Excel errors | `#DIV/0!` and similar become `null`, counted in the column's `errors` |
| Numbers | `1,234.56`, `1.234,56`, `1 234,56`, `(12.50)` (negative) and `45-`. The decimal mark is decided per column; `;`-delimited CSVs default to `,` |
| Currency | `$`, `€`, `£`, `৳`, `Tk`, `USD`, `BDT`, and Excel formats such as `"$"#,##0.00` or `[$€-407]`. The value is a number, and the column's `currency` holds the ISO code |
| Percent | `15%`, or Excel `0.15` formatted as `0%`, becomes `0.15` |
| Dates | ISO, `dd/mm/yyyy`, `mm/dd/yyyy`, `dd.mm.yyyy`, `28 Nov 2026`, `Nov 28, 2026` and two-digit years, plus Excel date cells (1900 and 1904 epochs). The output is ISO `2026-11-28` (or `2026-11-28T14:05:00`). The order is decided per column from unambiguous values; when every value is ambiguous, `SPREADSHEET_DATE_DAYFIRST` decides and a warning is added |
| IDs and codes | `007`, long digit strings and phone numbers stay text, never numbers |
| Column type | One of `integer`, `number`, `currency`, `percent`, `date`, `datetime`, `time`, `boolean`, `text`, `mixed`. Values that do not fit their column's type are kept as they are and counted in `invalid` |

The output is general. Nothing assumes a sheet is an invoice.

## Safety

- **Formulas are never executed.** XLSX is opened with `data_only=True`, so only the result Excel stored is read. Formulas with no stored result become `null` and are listed (`formulas_without_cached_value`, `uncalculated_formula_cells`). XLS gives only stored results. External links are not loaded.
- **CSV injection.** Text starting with `=`, `+`, `-` or `@` is stored as text and counted in the column's `formula_like`. Escape these values before exporting them to Excel again.
- **XML attacks.** The bundled expat parser rejects entity bombs ("billion laughs") and never resolves external entities; a test covers this. The upload check limits the uncompressed size of XLSX files (zip bombs) and rejects macro workbooks.
- **Malformed files** fail with a clear code:

| Code | Cause |
|---|---|
| `corrupted_spreadsheet` | The file can't be opened as the claimed format |
| `malformed_spreadsheet` | Unclosed CSV quote, or NUL bytes |
| `password_protected` | The workbook is encrypted |
| `spreadsheet_too_large` | More than `SPREADSHEET_MAX_CELLS` filled cells, or more than `SPREADSHEET_MAX_COLUMNS` columns |
| `no_data` | No sheet has any data rows |

## CSV encodings

CSV encoding is detected in this order:

1. A BOM: UTF-8, UTF-16 or UTF-32. Excel's "Unicode Text" export is accepted at upload too.
2. Strict UTF-8.
3. Windows-1252.
4. Latin-1.

Options 3 and 4 add a warning. The delimiter (`,`, `;`, tab or `|`) is the one that splits the first lines most consistently. Rows with too few or too many fields are padded and reported.

## What is stored

- `spreadsheet_rows`: one row per data row (`sheet_index`, `sheet_name`, `row_number`, `cells`), inserted in batches of `SPREADSHEET_ROW_BATCH_SIZE`.
- `extracted_texts`: one row per sheet (`page_number` = sheet index, method `spreadsheet`).
  - It holds readable text: the sheet name, the preamble, the header line and the rows. This text is searchable.
  - It is capped at `SPREADSHEET_MAX_TEXT_CHARS`, with a note saying how many rows were left out. All rows are still stored in `spreadsheet_rows`.
  - Empty sheets have `page_kind = empty`.
- `documents.page_count` = the number of sheets.
- `documents.file_metadata.spreadsheet`: format, encoding, delimiter, sheet names, total rows, warnings, and for each sheet its header row, range, preamble, merged ranges, formula facts and columns.
- `processing_history`: operation `text_extraction`, status `succeeded`, or `failed` with `"<code>: <message>"`. On failure the document becomes `failed`.

Example SQL query over the structured rows:

```sql
SELECT row_number, cells->>'customer' AS customer, (cells->>'amount')::numeric AS amount
FROM spreadsheet_rows
WHERE document_id = '<id>' AND sheet_name = 'Invoices'
ORDER BY row_number;
```

## Running it by hand

```bash
cd backend
python -m app.cli.extract_spreadsheet <document-id> --rows 5
```

Sample files are in `sample_data/spreadsheets/`. Regenerate them with `python -m tests.spreadsheet_samples ../sample_data/spreadsheets`.

## Settings

| Variable | Default |
|---|---|
| `SPREADSHEET_MAX_CELLS` | 5,000,000 |
| `SPREADSHEET_MAX_COLUMNS` | 1000 |
| `SPREADSHEET_ROW_BATCH_SIZE` | 1000 |
| `SPREADSHEET_MAX_TEXT_CHARS` | 200,000 |
| `SPREADSHEET_DATE_DAYFIRST` | true (`01/02/2026` = 1 February) |

## Not handled yet

- More than one table inside a single sheet. They are read as one table.
- Headers spanning two rows (for example "Amount" above "Net / VAT"). Only the upper row is used.
- Recalculating formulas. This is deliberately never done.
