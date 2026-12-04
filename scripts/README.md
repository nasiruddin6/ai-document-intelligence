# Scripts

Developer and operations helper scripts. Each script should be runnable on its own, idempotent where possible, and documented with a usage header.

Planned:
| Script | Purpose |
|--------|---------|
| `generate_sample_invoices.py` | Create synthetic invoice PDFs and spreadsheets in `sample_data/` |
| `seed_db.py` | Load sample documents through the API for local demos |
| `check_env.sh` | Check prerequisites (Python, Node, Docker, Tesseract) and `.env` keys |

Scripts must read configuration from environment variables and never hard-code secrets.
