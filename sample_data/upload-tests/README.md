# Upload test files

Small, **synthetic** files for trying the upload API by hand (Swagger UI or curl).
Nothing here is real data.

## `valid/`: each should be accepted (`created`, or `duplicate` on re-upload)

| File | Type |
|---|---|
| `invoice.pdf` | PDF |
| `receipt.jpg` | JPEG image |
| `receipt.png` | PNG image |
| `scan.tiff` | TIFF image |
| `invoice-lines.xlsx` | Excel workbook |
| `invoice-lines.csv` | CSV |

No `.xls` is included: none of the project's libraries can write the legacy
format. To test `.xls`, save any spreadsheet as "Excel 97-2003 Workbook" in
Excel or LibreOffice.

## `invalid/`: each should be rejected with the error code shown

| File | Expected `error.code` | Why |
|---|---|---|
| `fake-invoice.pdf` | `signature_mismatch` | Bytes are a Windows executable, not a PDF |
| `truncated.pdf` | `corrupted_file` | PDF cut off before its end marker |
| `not-an-image.png` | `signature_mismatch` | Plain text with a `.png` name |
| `macro-workbook.xlsx` | `macro_not_allowed` | Contains a VBA macro project |
| `binary.csv` | `signature_mismatch` | Binary bytes inside a "text" file |
| `empty.pdf` | `empty_file` | Zero bytes |
| `program.exe` | `unsupported_file_type` | Extension not allowed |

These files are inert (they contain no working code), but they look
suspicious on purpose. Don't open them in desktop applications.
