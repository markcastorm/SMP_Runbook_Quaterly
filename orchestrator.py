"""
orchestrator.py - run the SMP quarterly pipeline.

    1. scraper.download()              PDFs still to process, or "no new data"
    2. extractor.extract()             in worker processes, started as each PDF
                                       arrives (downloads and extraction overlap)
    3. file_generator.generate_files() DATA + META + ZIP per release
    4. scraper.mark_processed()        record the release in state.json
    5. file_generator.refresh_latest() output/latest = this run's files

Files and state.json are written by the main process only.
"""

import logging
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime

import config
import extractor
import file_generator
import scraper

logger = logging.getLogger(__name__)

_LOG_FORMAT = '%(asctime)s [%(levelname)s] %(message)s'
_LOG_DATEFMT = '%Y-%m-%d %H:%M:%S'


def _setup_logging():
    logging.basicConfig(stream=sys.stdout, level=logging.INFO,
                        format=_LOG_FORMAT, datefmt=_LOG_DATEFMT)


def _extract_worker(pdf_path):
    """Runs in a worker process: extract one PDF."""
    return extractor.extract(pdf_path)


def _finish_release(item, extraction, run_stamp):
    """Main process: write files + update state for one extracted release."""
    release = item['release']
    if not extraction['rows']:
        raise ValueError("no data extracted")
    files = file_generator.generate_files(extraction, run_stamp, release['key'])
    scraper.mark_processed(
        release,
        pdf=os.path.relpath(item['pdf_path'], config.BASE_DIR),
        output=os.path.relpath(files['data_path'], config.BASE_DIR),
        received_by=str(extraction.get('received_by') or ''),
        last_release_date=files['last_release_date'],
        quarters=[r['period'] for r in extraction['rows']],
        method=extraction.get('method', 'text'),
        located_by=extraction.get('located_by', 'question'),
    )
    if extraction.get('located_by') not in (None, 'question'):
        logger.warning(f"{release['label']}: table located by {extraction['located_by']} "
                       f"(the PDF layout changed) - please verify the values")
    files['release'] = release
    files['method'] = extraction.get('method', 'text')
    logger.info(f"{release['label']}: OK [{files['method']}] "
                f"{extraction['rows'][0]['period']} .. {extraction['rows'][-1]['period']} "
                f"({len(extraction['rows'])} quarter(s))")
    return files


def main():
    """Run the full pipeline.
    Returns 0 on success (incl. no new data), 1 when nothing could be produced
    or the newest release failed."""
    _setup_logging()
    run_stamp = datetime.now().strftime(config.RUN_FOLDER_FORMAT)
    try:
        logger.info(f"=== SMP quarterly pipeline started (run {run_stamp}) ===")

        # ── Steps 1-4 as one stream ──────────────────────────────────────────
        # Each PDF goes to an extraction worker the moment it is downloaded,
        # while the browser fetches the next one.  Files and state.json are
        # written here, in the main process, as each extraction finishes.
        done, failed = [], []
        pool, futures = None, {}

        def fail(item, exc):
            logger.error(f"{item['release']['label']}: FAILED - {exc}")
            scraper.mark_failed(item['release'], exc)
            failed.append((item['release'], str(exc)))

        def finish(future):
            item = futures.pop(future)
            try:
                done.append(_finish_release(item, future.result(), run_stamp))
            except Exception as exc:
                fail(item, exc)

        def collect_finished():
            for future in [f for f in futures if f.done()]:
                finish(future)

        def on_download(item):
            nonlocal pool
            collect_finished()
            if not item['pdf_path']:
                fail(item, item['error'] or 'download failed')
                return
            if pool is None:
                workers = max(1, min(config.BULK_MAX_WORKERS, item['total']))
                logger.info(f"Extraction runs alongside the downloads "
                            f"({workers} worker process(es))")
                pool = ProcessPoolExecutor(max_workers=workers,
                                           initializer=_setup_logging)
            futures[pool.submit(_extract_worker, item['pdf_path'])] = item

        logger.info("Step 1: Checking the site for releases to process...")
        try:
            result = scraper.download(os.path.join(config.DOWNLOAD_DIR, run_stamp),
                                      on_download=on_download)
            newest = result['newest']

            if result['status'] == 'no_new_data':
                prev = scraper.load_state()['processed'].get(newest['key'], {})
                logger.info(f"NO NEW DATA - last available data was for {newest['label']}"
                            + (f" (processed on {prev['processed_at']})" if prev else ''))
                for p in result['pending']:
                    logger.info(f"Awaiting results for: {p}")
                logger.info("=== SMP quarterly pipeline finished: nothing to do ===")
                return 0

            if futures:
                logger.info(f"Downloads finished - waiting for {len(futures)} "
                            f"extraction(s) still running")
        finally:
            # every PDF that was downloaded is processed, even if the scraper
            # stopped half way
            for future in as_completed(list(futures)):
                finish(future)
            if pool is not None:
                pool.shutdown(wait=True, cancel_futures=True)

        # ── Step 5: latest ──────────────────────────────────────────────────
        done.sort(key=lambda d: d['release']['key'])
        if done:
            file_generator.refresh_latest(done)

        # ── Summary ─────────────────────────────────────────────────────────
        logger.info(f"Processed {len(done)} release(s), {len(failed)} failed")
        ocr = [d['release']['label'] for d in done if d['method'] == 'ocr']
        if ocr:
            logger.warning(f"Read by OCR - please spot-check ({len(ocr)}): {', '.join(ocr)}")
        for release, err in sorted(failed, key=lambda f: f[0]['key']):
            logger.error(f"FAILED {release['label']}: {err}")
        if done:
            logger.info(f"Output:   {done[0]['run_dir']}")
            logger.info(f"Latest:   {config.LATEST_DIR}")

        newest_failed = any(r['key'] == newest['key'] for r, _ in failed)
        if not done or newest_failed:
            logger.error("=== SMP quarterly pipeline finished with errors ===")
            return 1
        logger.info("=== SMP quarterly pipeline completed"
                    + (" (with some failed releases - see above) ===" if failed
                       else " successfully ==="))
        return 0

    except Exception as exc:
        logger.exception(f"Pipeline failed: {exc}")
        return 1
