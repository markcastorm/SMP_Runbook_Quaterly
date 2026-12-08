"""
file_generator.py - write the DATA .xls, META .xls and ZIP for one release.

    output/<YYYYMMDD_HHMMSS>/<YYYY-MM>/SMP_Q_DATA_<YYYYMMDD>.xls
    output/<YYYYMMDD_HHMMSS>/<YYYY-MM>/SMP_Q_META_<YYYYMMDD>.xls
    output/<YYYYMMDD_HHMMSS>/<YYYY-MM>/SMP_Q_<YYYYMMDD>.zip
    output/latest/<YYYY-MM>/...          (wiped and refilled every run)

Public: generate_files(), refresh_latest(), compute_last_release_date()
"""

import logging
import os
import shutil
import zipfile
from datetime import datetime, timedelta

import xlwt
from dateutil.relativedelta import relativedelta

import config

logger = logging.getLogger(__name__)


# ── LAST_RELEASE_DATE ─────────────────────────────────────────────────────────

def compute_last_release_date(received_by, fallback=None):
    """Runbook rule: nearest business day one month after the "Received by"
    date, at 10:00:00.  Saturday -> Friday, Sunday -> Monday."""
    if received_by is None:
        target = fallback or datetime.now()
        if isinstance(target, datetime):
            target = target.date()
        logger.warning("'Received by' date not found in the PDF - "
                       f"LAST_RELEASE_DATE based on the run date {target} instead")
    else:
        target = received_by + relativedelta(months=config.LAST_RELEASE_MONTH_OFFSET)
    if target.weekday() == 5:
        target -= timedelta(days=1)
    elif target.weekday() == 6:
        target += timedelta(days=1)
    return f"{target.strftime('%Y-%m-%d')}T{config.LAST_RELEASE_TIME}"


# ── DATA ──────────────────────────────────────────────────────────────────────

def _write_data(rows, path):
    wb = xlwt.Workbook(encoding='utf-8')
    ws = wb.add_sheet(config.DATA_SHEET_NAME)

    ws.write(0, 0, config.HEADER_ROW1_FIRST_CELL)
    ws.write(1, 0, config.HEADER_ROW2_FIRST_CELL)
    for c, col in enumerate(config.COLUMNS, start=1):
        ws.write(0, c, col['code'])
        ws.write(1, c, col['description'])

    for r, row in enumerate(rows, start=2):
        ws.write(r, 0, row['period'])
        for c, col in enumerate(config.COLUMNS, start=1):
            value = row.get(col['row_key'])
            if value is None:
                if config.NA_OUTPUT_VALUE != '':
                    ws.write(r, c, config.NA_OUTPUT_VALUE)
                continue                      # source left it empty -> empty cell
            ws.write(r, c, int(value) if col['kind'] == 'count' else float(value))

    wb.save(path)
    logger.info(f"DATA written: {path} ({len(rows)} period row(s))")


# ── META ──────────────────────────────────────────────────────────────────────

def _meta_rows(last_release_date):
    out = []
    for col in config.COLUMNS:
        row = dict(config.META_STATIC)
        row.update(config.META_KIND_OVERRIDES.get(col['kind'], {}))
        row['CODE'] = col['code']
        suffix = '.' + config.FREQUENCY_CODE
        row['CODE_MNEMONIC'] = (col['code'][:-len(suffix)]
                                if col['code'].endswith(suffix) else col['code'])
        row['DESCRIPTION'] = col['description']
        row['LAST_RELEASE_DATE'] = last_release_date
        out.append(row)
    return out


def _write_meta(last_release_date, path):
    wb = xlwt.Workbook(encoding='utf-8')
    ws = wb.add_sheet(config.META_SHEET_NAME)
    for c, name in enumerate(config.META_COLUMNS):
        ws.write(0, c, name)
    for r, row in enumerate(_meta_rows(last_release_date), start=1):
        for c, name in enumerate(config.META_COLUMNS):
            ws.write(r, c, row.get(name, ''))
    wb.save(path)
    logger.info(f"META written: {path}")


# ── ZIP / latest ──────────────────────────────────────────────────────────────

def _write_zip(path, files):
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f, os.path.basename(f))
    logger.info(f"ZIP written: {path}")


def refresh_latest(results):
    """Empty output/latest and copy this run's files into it.
    results : list of dicts returned by generate_files().  Files of a release
    written into a sub-folder keep that sub-folder inside latest/."""
    latest = config.LATEST_DIR
    os.makedirs(latest, exist_ok=True)
    for name in os.listdir(latest):
        target = os.path.join(latest, name)
        try:
            if os.path.isdir(target):
                shutil.rmtree(target)
            else:
                os.remove(target)
        except OSError as exc:
            logger.warning(f"Could not remove stale file {target}: {exc}")
    count = 0
    for res in results:
        dest = os.path.join(latest, res['subfolder']) if res.get('subfolder') else latest
        os.makedirs(dest, exist_ok=True)
        for f in (res['data_path'], res['meta_path'], res['zip_path']):
            shutil.copy2(f, os.path.join(dest, os.path.basename(f)))
            count += 1
    logger.info(f"latest/ refreshed: {latest} ({count} file(s))")
    return latest


# ── Public entry point ────────────────────────────────────────────────────────

def generate_files(extraction, run_stamp=None, subfolder=None):
    """Write DATA + META + ZIP for one release into output/<run_stamp>/ (or
    output/<run_stamp>/<subfolder>/ - used by bulk runs, one folder per
    release, because every release uses the same file names).
    Call refresh_latest([...]) once afterwards."""
    rows = extraction['rows']
    if not rows:
        raise ValueError("No rows to write")

    now = datetime.now()
    run_stamp = run_stamp or now.strftime(config.RUN_FOLDER_FORMAT)
    file_date = now.strftime(config.FILE_DATE_FORMAT)
    run_dir = os.path.join(config.OUTPUT_DIR, run_stamp)
    out_dir = os.path.join(run_dir, subfolder) if subfolder else run_dir
    os.makedirs(out_dir, exist_ok=True)

    ext = config.OUTPUT_EXTENSION
    data_path = os.path.join(out_dir, f'{config.OUTPUT_DATA_PREFIX}{file_date}{ext}')
    meta_path = os.path.join(out_dir, f'{config.OUTPUT_META_PREFIX}{file_date}{ext}')
    zip_path  = os.path.join(out_dir, f'{config.OUTPUT_ZIP_PREFIX}{file_date}.zip')

    last_release_date = compute_last_release_date(extraction.get('received_by'), now)

    _write_data(rows, data_path)
    _write_meta(last_release_date, meta_path)
    _write_zip(zip_path, [data_path, meta_path])

    return {
        'run_dir': run_dir,
        'subfolder': subfolder,
        'data_path': data_path,
        'meta_path': meta_path,
        'zip_path': zip_path,
        'latest_dir': config.LATEST_DIR,
        'last_release_date': last_release_date,
    }
