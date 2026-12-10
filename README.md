# SMP Quarterly — FRBNY Survey Modal Forecasts Pipeline

Automated extraction of the **quarterly "Federal Funds Target Rate or Range Modal Forecasts"** from the Federal Reserve Bank of New York survey *Results* PDFs (Survey of Market Expectations from 2025, Survey of Market Participants 2014–2024).

**Provider**: AfricaAI | **Dataset**: SMP | **Country**: USA | **Frequency**: Quarterly
**Source**: https://www.newyorkfed.org/markets/survey_market_participants
**Unit**: percent (rates), count (number of respondents)

This folder is the quarterly runbook. The annual and daily runbooks live in sibling folders (`SMP_Runbook_Annual`, `SMP_Runbook_Daily`). Shared reference material (runbook document, sample data, sample PDFs, technical notes) is in `../Project_information/`.

---

## Quick start

```bash
cd SMP_Runbook_Quaterly
python main.py
```

Each run:

1. Opens the FRBNY survey page in a stealth Chrome browser and reads every release that has a **Results** link.
2. Compares them with `state.json` and keeps the ones not processed yet.
3. Downloads each new Results PDF by clicking its link.
4. Extracts the quarterly columns of the modal-forecast table from each PDF.
5. Writes a DATA `.xls`, a META `.xls` and a ZIP per release, and refreshes `output/latest/`.
6. Records the release in `state.json`.

If nothing is new, the run logs `NO NEW DATA - last available data was for <Month Year>` and exits without writing anything.

Exit code: `0` on success or no new data, `1` if nothing could be produced or the newest release failed.

---

## What is collected

For the question *"Provide your estimate of the most likely outcome (i.e., the mode) for the target federal funds rate or range…"* the PDF shows one or more statistics tables. The pipeline keeps the **quarter** columns (and half-year columns in older PDFs) and ignores the FOMC-meeting and annual columns.

| Column code | Description |
|---|---|
| `SMP.TARGETRATE.25THPERCENTILE.Q` | Estimates of the most likely outcome, Target Rate, 25th Percentile, Quarterly |
| `SMP.TARGETRATE.MEDIAN.Q` | Estimates of the most likely outcome, Target Rate, Median, Quarterly |
| `SMP.TARGETRATE.75THPERCENTILE.Q` | Estimates of the most likely outcome, Target Rate, 75th Percentile, Quarterly |
| `SMP.TARGETRATE.NUMBEROFRESPONDENTS.Q` | Estimates of the most likely outcome, Target Rate, Number of Respondents, Quarterly |

The data is **not cumulative**: every PDF carries its own set of forecast quarters, so each release produces its own complete DATA file. There is no master file.

Half-year columns follow the runbook rule: `2019 H1` is stored as `2019-Q2` and `2019 H2` as `2019-Q4`; the quarters in between are skipped.

---

## Output

```
downloads/<YYYYMMDD_HHMMSS>/<YYYY-MM>/<original name>.pdf

output/<YYYYMMDD_HHMMSS>/<YYYY-MM>/SMP_Q_DATA_<YYYYMMDD>.xls
output/<YYYYMMDD_HHMMSS>/<YYYY-MM>/SMP_Q_META_<YYYYMMDD>.xls
output/<YYYYMMDD_HHMMSS>/<YYYY-MM>/SMP_Q_<YYYYMMDD>.zip

output/latest/<YYYY-MM>/...        wiped and refilled by every run that produces output
```

* `<YYYYMMDD_HHMMSS>` is the run timestamp; `<YYYY-MM>` is the release month; `<YYYYMMDD>` in file names is the run date.
* `output/latest/` always mirrors the most recent run that produced files. After a bulk run it holds one folder per release; after a normal run it holds only the newly released month.

### DATA file layout

```
(blank) | SMP.TARGETRATE.25THPERCENTILE.Q | SMP.TARGETRATE.MEDIAN.Q | SMP.TARGETRATE.75THPERCENTILE.Q | SMP.TARGETRATE.NUMBEROFRESPONDENTS.Q
(blank) | Estimates of the most likely outcome, Target Rate, 25th Percentile, Quarterly | … | … | …
2027-Q3 | 4.13 | 4.38 | 4.38 | 63
2027-Q4 | 3.88 | 4.38 | 4.38 | 63
…
```

The two header rows, the blank first cells and the column order are fixed in `config.py` (`COLUMNS`, `HEADER_ROW1_FIRST_CELL`, `HEADER_ROW2_FIRST_CELL`). Rates are written as numbers without the percent sign; respondents as integers; a cell the source left empty stays empty.

### META file

One row per column code. Static fields come from `config.META_STATIC`; `LAST_RELEASE_DATE` is computed per release as the nearest business day one month after the "Received by" date printed on the PDF cover, at `10:00:00` (runbook rule).

---

## Configuration (`config.py`)

| Setting | Default | Meaning |
|---|---|---|
| `HEADLESS_MODE` | `True` | Run Chrome without a window. Must be `True` in Docker. |
| `BULK_MODE` | `True` | Process every release not yet in `state.json` (oldest first). `False` = newest release only. |
| `TARGET_RELEASE` | `None` | `'YYYY-MM'` to process one specific release. Overrides `BULK_MODE`. |
| `SKIP_IF_PROCESSED` | `True` | Skip releases already in `state.json`. Set `False` to force a re-run. |
| `MAX_FAILED_ATTEMPTS` | `2` | A failing release is retried on later runs until it has failed this many times. |
| `BULK_MAX_WORKERS` | `4` | Worker processes for PDF extraction; they run while the downloads continue. |
| `BULK_DOWNLOAD_DELAY` | `(1.0, 2.5)` | Random pause in seconds between two downloads. |
| `OCR_FALLBACK_ENABLED` | `True` | Use OCR when the PDF text layer cannot be read. |
| `OCR_DPI` | `300` | Render resolution for OCR. |

Keyword lists that drive discovery (edit these when the source changes wording):

| List | Used for |
|---|---|
| `SECTION_HEADINGS`, `RESULTS_KEYWORDS`, `RESULTS_PREFER_KEYWORDS`, `RESULTS_EXCLUDE_KEYWORDS`, `EXPAND_KEYWORDS` | Finding the releases and their Results links on the page |
| `ANCHOR_PHRASES` | Exact wording of the question that introduces the table |
| `ANCHOR_KEYWORD_SETS`, `TABLE_TITLE_KEYWORDS` | Fallbacks when the question is reworded or missing |
| `ROW_LABEL_PATTERNS` | Recognising the 25th / median / 75th / respondents rows |
| `QUARTER_PATTERNS`, `HALF_YEAR_PATTERNS` | Recognising quarter and half-year column headers |
| `PREFERRED_TABLE_TITLES` | Choosing between several tables that show the same quarters |

---

## State tracking (`state.json`)

```json
{
  "processed": {
    "2026-10": {
      "label": "October 2026",
      "url": "https://www.newyorkfed.org/…/oct-2026-sme-results.pdf",
      "pdf": "downloads\\…\\2026-10\\oct-2026-sme-results.pdf",
      "output": "output\\…\\2026-10\\SMP_Q_DATA_20261208.xls",
      "received_by": "2026-10-19",
      "last_release_date": "2026-11-19T10:00:00",
      "quarters": ["2027-Q3", "…", "2028-Q4"],
      "method": "text",
      "processed_at": "2026-12-08 10:50:40"
    }
  },
  "failed": {
    "2014-01": { "error": "…", "attempts": 2, "failed_at": "…" }
  },
  "last_release": "2026-10"
}
```

* A release is listed under `processed` only after its output files exist.
* A release that fails is listed under `failed` with the error and is retried until `attempts` reaches `MAX_FAILED_ATTEMPTS`.
* To reprocess a release, delete its entry (from `processed` or `failed`) and run again, or use `TARGET_RELEASE` with `SKIP_IF_PROCESSED = False`.
* To rebuild the whole back-history, delete `state.json` and run with `BULK_MODE = True`.

---

## How it works

```
main.py -> orchestrator.main()
             |
             |-- scraper.download()                 one browser session
             |     discover_releases(html)          tables -> "Results" column -> all links
             |     _select_releases()               bulk / newest / target, minus state.json
             |     _fetch_one() per release         click -> direct navigation -> requests
             |
             |-- extractor.extract(pdf)             worker processes, started as each PDF lands
             |     question -> tables after it -> columns by x-position -> quarters
             |     fallbacks: keyword match, table title, OCR
             |
             |-- file_generator.generate_files()    DATA + META + ZIP per release
             |-- scraper.mark_processed() / mark_failed()
             `-- file_generator.refresh_latest()
```

**Download and extraction overlap.** Each PDF is handed to an extraction worker process the moment it is saved, while the browser goes on to the next download. Output files and `state.json` are written by the main process as each extraction finishes, so a bulk run never waits for all downloads before processing starts, and an interrupted run keeps everything finished so far. If the scraper stops part way, every PDF already downloaded is still processed.

**Scraper.** Chrome is driven through `undetected-chromedriver` with `selenium-stealth`, with random pauses, scrolling and real mouse movement before each click. Releases are read from the page HTML rather than from fixed selectors. Rows that have a Questions link but no Results link yet are reported as "awaiting results". Releases from 2022 and earlier are hidden behind a "Show More" control, which the scraper clicks before clicking their links.

**Extractor.** `fitz.find_tables()` is not used: on these PDFs it merges a whole row into one cell. Instead the page words are grouped into lines, statistics rows are recognised by their labels, columns are rebuilt from the x-position of every number, and each column header is read from the words above it. Tables on the same page as the question, on the next page, split over two pages, without a title, or with quarters as rows are all handled.

**OCR fallback.** Releases from November 2022 to September 2025 embed table fonts whose digits and capitals do not decode to text, and a few PDFs contain the table or the cover page as an image. When the text layer yields no table, the same logic runs on Tesseract OCR output of the rendered pages. The log and `state.json` mark those releases with `method: ocr`.

**Safety checks.** A table is rejected if the 25th, median and 75th percentiles are out of order or a rate is outside a plausible range. A release that cannot be read is recorded as failed; no output is written for it.

Full technical detail, including every function, is in `../Project_information/Claude.md`.

---

## Current status of the back-history

A bulk run on 2026-12-08 processed all 103 releases on the site (January 2014 to October 2026):

| Result | Count | Notes |
|---|---|---|
| Processed from the text layer | 73 | |
| Processed by OCR | 25 | Nov 2022 – Sep 2025, plus Apr/May 2019 (table is an image). Worth a spot-check. |
| Failed | 5 | Jan, Mar, Apr, Jun, Jul 2014 — values are printed as ranges ("0-.25%") with half-year columns only. |

Known limitations of the back-history:

* **September 2014 – January 2016** PDFs print three tables for the same quarters (top of target range, bottom of target range, target rate). The pipeline uses the "Target Rate" table (`PREFERRED_TABLE_TITLES`), which has far fewer respondents than the range tables.
* **September 2014 – December 2016** PDFs print no "Received by" date, so `LAST_RELEASE_DATE` for those 19 releases fell back to the run date.

Neither affects new releases.

---

## Requirements

All packages are pre-installed in the SIMBA Docker image; there is no `requirements.txt`.

| Package | Purpose |
|---|---|
| `selenium`, `undetected-chromedriver`, `selenium-stealth` | Browser automation |
| `beautifulsoup4`, `requests` | Page parsing, download fallback |
| `PyMuPDF` (`fitz`) | PDF text and rendering |
| `pytesseract`, `Pillow` + Tesseract binary | OCR fallback |
| `xlwt` | `.xls` output |
| `python-dateutil` | `LAST_RELEASE_DATE` month arithmetic |
| Google Chrome | Browser |

Developed and tested on Windows 11 (Python 3.13). The Linux/Docker code paths (Chrome version detection via CLI, Tesseract on `PATH`) are written but had not been run in a container at the time of writing.

---

## Troubleshooting

| Symptom | What to do |
|---|---|
| `NO NEW DATA` but a new release is on the site | The row probably has no Results link yet (check the "Awaiting results for" log line), or the release is under `failed` in `state.json` with the attempt limit reached. |
| `Target table not found` | The question wording changed beyond the fallbacks. Add the new wording to `ANCHOR_PHRASES`. |
| `table located by reworded question / table title` warning | The PDF layout changed and a fallback was used. Verify the values, then add the new wording to `config.py`. |
| `values were read by OCR` warning | The PDF text layer is unreadable. Spot-check the numbers against the PDF. |
| `percentiles out of order` | A table was mis-read. Open the PDF and check the layout; the release is under `failed`. |
| `No survey 'Results' links found` | The page structure changed beyond all fallbacks. Check `RESULTS_KEYWORDS` and `SECTION_HEADINGS`. |
| OCR fallback unavailable | Install Tesseract (on `PATH` for Linux, default install folder on Windows). |
| Want to watch the browser | Set `HEADLESS_MODE = False` (local only). |
