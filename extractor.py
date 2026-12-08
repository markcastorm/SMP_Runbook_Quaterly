"""
extractor.py - read the quarterly "Federal Funds Target Rate or Range Modal
Forecasts" figures from a survey Results PDF.

Locates the question, rebuilds the tables that follow it from word positions,
and keeps the quarter / half-year columns.  Falls back to OCR when the PDF text
layer is unreadable.

Public: extract(pdf_path) -> dict with 'rows', 'received_by', 'survey_label',
        'anchor_page', 'table_pages', 'other_columns', 'method', 'located_by'
"""

import logging
import os
import re
import shutil
import statistics
import sys
from datetime import date

import fitz  # PyMuPDF

import config

logger = logging.getLogger(__name__)

_NUM_RE     = re.compile(r'^[-+−–]?\d+(?:[.,]\d+)?%?$')
_MISSING_RE = re.compile(r'^(n/?a|n\.a\.|-{1,3}|–|—)$', re.I)
_MONTH_ABBR = r'(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?'
_PERIODISH_RE = re.compile(
    r'^(?:'
    r'(?:19|20)\d{2}[,.]?'               # year
    r'|(?:19|20)?\d{2}?[:/-]?[qh][1-4]'  # Q3, H1, 2027Q3
    r'|[qh][1-4][:/-]?(?:(?:19|20)\d{2})?'
    r'|' + _MONTH_ABBR +
    r'|\d{1,2}(?:\s*[-–/]\s*\d{0,2})?[,.]?'   # 27-28, 31 -, 1
    r'|[-–/]'
    r')$', re.I)
# "3a)", "3.", "b)", "(c)", "4-b." ... a question / sub-question number
_MARKER_RE = re.compile(r'^\(?(?:\d{1,2}[-.]?[a-z]{0,2}|[a-z]{1,2})[).:]$', re.I)


# ── Text geometry helpers ─────────────────────────────────────────────────────

class _Words:
    """Supplies the words of a page as (x0, y0, x1, y1, text) in PDF points,
    either from the PDF text layer ('text') or from OCR of the rendered page
    ('ocr').  Lines are cached per page."""

    def __init__(self, doc, mode='text'):
        self.doc, self.mode, self._cache = doc, mode, {}

    def lines(self, pno):
        if pno not in self._cache:
            if self.mode == 'ocr':
                words = _ocr_words(self.doc[pno])
            else:
                words = [tuple(w[:5]) for w in self.doc[pno].get_text('words')]
            self._cache[pno] = _build_lines(words, uniform=(self.mode == 'ocr'))
        return self._cache[pno]


def _tesseract_ready():
    """Make sure pytesseract can find the tesseract binary (PATH on Linux /
    Docker, default install folders on Windows)."""
    try:
        import pytesseract
    except ImportError:
        return False
    if shutil.which('tesseract'):
        return True
    if sys.platform == 'win32':
        for root in (os.environ.get('PROGRAMFILES'), os.environ.get('PROGRAMFILES(X86)'),
                     os.environ.get('LOCALAPPDATA')):
            if not root:
                continue
            for sub in ('Tesseract-OCR', os.path.join('Programs', 'Tesseract-OCR')):
                exe = os.path.join(root, sub, 'tesseract.exe')
                if os.path.exists(exe):
                    pytesseract.pytesseract.tesseract_cmd = exe
                    return True
    return False


def _ocr_words(page):
    """OCR a page and return its words in PDF-point coordinates."""
    import pytesseract
    from PIL import Image

    zoom = config.OCR_DPI / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY, alpha=False)
    img = Image.frombytes('L', (pix.width, pix.height), pix.samples)
    data = pytesseract.image_to_data(
        img, config=config.OCR_TESSERACT_CONFIG, output_type=pytesseract.Output.DICT)
    words = []
    for i, text in enumerate(data['text']):
        text = _clean_ocr_token(text)
        if not text:
            continue
        try:
            if float(data['conf'][i]) < 0:
                continue
        except (TypeError, ValueError):
            pass
        x, y, w, h = (data['left'][i], data['top'][i], data['width'][i], data['height'][i])
        words.append((x / zoom, y / zoom, (x + w) / zoom, (y + h) / zoom, text))
    return words


def _clean_ocr_token(text):
    """Strip table-border debris OCR glues onto a token ('|4.13%', '63_')."""
    text = (text or '').strip().strip('|[]{}_~`\'"\u2018\u2019\u201c\u201d')
    return text.strip()


def _build_lines(words, uniform=False):
    """Group words into lines; each line is a dict with its words sorted
    left-to-right.  uniform=True (OCR) uses one tolerance for the whole page
    because OCR boxes hug each glyph and vary in height."""
    words = [w for w in words if str(w[4]).strip()]
    if not words:
        return []
    page_h = statistics.median(w[3] - w[1] for w in words)
    words.sort(key=lambda w: ((w[1] + w[3]) / 2.0, w[0]))
    lines, current, cur_y = [], [], None
    for w in words:
        yc = (w[1] + w[3]) / 2.0
        tol = max(2.0, 0.45 * (page_h if uniform else (w[3] - w[1])))
        if current and abs(yc - cur_y) <= tol:
            current.append(w)
            cur_y = sum((x[1] + x[3]) / 2.0 for x in current) / len(current)
        else:
            if current:
                lines.append(current)
            current, cur_y = [w], yc
    lines.append(current)

    out = []
    for ws in lines:
        ws.sort(key=lambda w: w[0])
        out.append({
            'y':  sum((w[1] + w[3]) / 2.0 for w in ws) / len(ws),
            'y0': min(w[1] for w in ws),
            'y1': max(w[3] for w in ws),
            'x0': ws[0][0],
            'h':  max(statistics.median(w[3] - w[1] for w in ws),
                      page_h if uniform else 0.0),
            'words': ws,
            'text': ' '.join(w[4] for w in ws),
        })
    return out


def _norm_token(text):
    return re.sub(r'[^a-z0-9]', '', text.lower())


def _phrase_tokens(phrase):
    return [t for t in (_norm_token(p) for p in phrase.split()) if t]


def _find_anchor(src):
    """Locate the anchor question.  Returns (page_index, line_index) or None.
    Tries every phrase in config.ANCHOR_PHRASES, in order."""
    for phrase in config.ANCHOR_PHRASES:
        target = _phrase_tokens(phrase)
        if not target:
            continue
        n = len(target)
        for pno in range(len(src.doc)):
            flat = []   # (token, line_index)
            for li, line in enumerate(src.lines(pno)):
                for w in line['words']:
                    tok = _norm_token(w[4])
                    if tok:
                        flat.append((tok, li))
            for i in range(len(flat) - n + 1):
                if flat[i][0] == target[0] and all(
                        flat[i + k][0] == target[k] for k in range(1, n)):
                    logger.info(
                        f"Anchor found on page {pno + 1} [{src.mode}] "
                        f"(phrase: '{phrase[:60]}...')")
                    return pno, flat[i][1]
    return None


# ── Statistic-row detection ───────────────────────────────────────────────────

def _is_value_token(text):
    return bool(_NUM_RE.match(text) or _MISSING_RE.match(text))


def _row_key(label):
    label = ' '.join(label.lower().split())
    for key, pattern in config.ROW_LABEL_PATTERNS:
        if re.match(r'(?:' + pattern + r')\W*$', label):
            return key
    return None


def _split_row(line, min_values=1, max_label=5):
    """Split a line into (label words, value words) where every word after the
    label is a number.  Yields every possible split, shortest label first, so
    labels that themselves contain a number ("Percentile 25") still work."""
    words = line['words']
    for k in range(1, min(max_label, len(words) - min_values) + 1):
        if all(_is_value_token(w[4]) for w in words[k:]):
            yield words[:k], words[k:]


def _parse_stat_line(line):
    """If the line is a statistics row, return (key, [value words]) else None."""
    for label, values in _split_row(line):
        key = _row_key(' '.join(w[4] for w in label))
        if key is not None:
            return key, values
    return None


def _parse_period_line(line):
    """Flipped layout: a row that starts with a quarter / half-year label and
    continues with numbers.  Returns (label text, [value words]) or None."""
    for label, values in _split_row(line, min_values=3, max_label=4):
        text = ' '.join(w[4] for w in label)
        if _classify_header(text)[0] in ('quarter', 'half'):
            return text, values
    return None


def _generic_row(line):
    """Any 'label + at least 3 numbers' row (used to delimit a flipped table)."""
    for label, values in _split_row(line, min_values=3, max_label=5):
        return ' '.join(w[4] for w in label), values
    return None


def _is_marker_line(line, margin_x):
    """True when the line starts a new numbered question ('3b)', '4.', 'b)')."""
    words = line['words']
    if len(words) < 2:
        return False
    first = words[0]
    if not _MARKER_RE.match(first[4]) or first[0] > margin_x + 30:
        return False
    nxt = words[2][4] if (_MARKER_RE.match(words[1][4]) and len(words) > 2) else words[1][4]
    return bool(re.match(r'[A-Za-z"\u201c(]', nxt))


def _to_number(text, kind):
    text = text.strip()
    if _MISSING_RE.match(text):
        return None
    cleaned = (text.replace('%', '').replace(',', '.')
                   .replace('−', '-').replace('–', '-'))
    try:
        value = float(cleaned)
    except ValueError:
        return None
    if kind == 'count':
        return int(round(value))
    return value


# ── Table reconstruction ──────────────────────────────────────────────────────

def _cluster_columns(stat_rows):
    """Cluster the x-centres of every value into column centres."""
    centres, widths = [], []
    for _, values in stat_rows:
        for w in values:
            centres.append((w[0] + w[2]) / 2.0)
            widths.append(w[2] - w[0])
    centres.sort()
    tol = max(4.0, 0.6 * statistics.median(widths))
    clusters = [[centres[0]]]
    for c in centres[1:]:
        if c - clusters[-1][-1] <= tol:
            clusters[-1].append(c)
        else:
            clusters.append([c])
    return [sum(c) / len(c) for c in clusters]


def _nearest(columns, x):
    idx = min(range(len(columns)), key=lambda i: abs(columns[i] - x))
    return idx, abs(columns[idx] - x)


def _header_cells(line):
    """Group the words of a header line into cells (words separated by no more
    than a normal space belong to the same cell)."""
    cells, current = [], [line['words'][0]]
    for w in line['words'][1:]:
        gap = w[0] - current[-1][2]
        if gap <= 0.8 * max(line['h'], 1.0):
            current.append(w)
        else:
            cells.append(current)
            current = [w]
    cells.append(current)
    return [((c[0][0] + c[-1][2]) / 2.0, ' '.join(w[4] for w in c)) for c in cells]


def _periodish(token):
    """True for tokens that belong in a period header (years, Q3, 3Q27, H1,
    month names, day ranges)."""
    t = token.strip().lower().strip(".,:;'\u2019()")
    if not t:
        return True
    return bool(_PERIODISH_RE.match(token.strip()) or re.fullmatch(
        r"(?:(?:19|20)?\d{2})?[-:/'\u2019]?(?:[qh][1-4]|[1-4][qh])[-:/'\u2019]?(?:(?:19|20)?\d{2})?"
        r"|quarter|half|first|second|third|fourth|1st|2nd|3rd|4th|of|end|year-end|ye", t))


def _looks_like_header(line):
    words = [w[4] for w in line['words']]
    hits = sum(1 for t in words if _periodish(t))
    return hits >= 1 and hits / len(words) >= 0.5


def _classify_header(text):
    """Return ('quarter', year, q) | ('half', year, h) | ('year', year) |
    ('other',)."""
    t = ' '.join(text.split())

    def _year(m):
        gd = m.groupdict()
        return int(gd['year']) if gd.get('year') else 2000 + int(gd['yy'])

    for pat in config.QUARTER_PATTERNS:
        m = re.search(pat, t, re.I)
        if m:
            gd = m.groupdict()
            q = int(gd['q']) if gd.get('q') else config.ORDINAL_WORDS[gd['qw'].lower()]
            return 'quarter', _year(m), q
    for pat in config.HALF_YEAR_PATTERNS:
        m = re.search(pat, t, re.I)
        if m:
            gd = m.groupdict()
            h = int(gd['h']) if gd.get('h') else config.ORDINAL_WORDS[gd['hw'].lower()]
            return 'half', _year(m), h
    if re.fullmatch(r'(?:19|20)\d{2}', t):
        return 'year', int(t)
    return ('other',)


def _title_above(lines, i, below):
    """Text of the line at index i when it is a short title just above."""
    if i < 0 or _parse_stat_line(lines[i]):
        return ''
    if below['y0'] - lines[i]['y1'] > 3.5 * max(below['h'], lines[i]['h']):
        return ''
    title = lines[i]['text'].strip()
    if title.endswith(('.', '?', ':')) or len(title.split()) > 10:
        return ''                            # question prose, not a table title
    return title


def _build_flipped_block(lines, i):
    """Flipped layout (periods down the side, statistics across the top).
    lines[i] is a period row.  Returns (block | None, next_index).  The block
    has the same shape as _build_block()'s."""
    n_vals = len(_parse_period_line(lines[i])[1])

    def is_row(line):
        g = _generic_row(line)
        return (g is not None and len(g[1]) == n_vals
                and not _parse_stat_line(line))

    start = i
    while start > 0 and is_row(lines[start - 1]):
        start -= 1
    end = i + 1
    while end < len(lines) and is_row(lines[end]):
        end += 1

    rows = [_generic_row(lines[k]) for k in range(start, end)]
    columns = _cluster_columns([(None, vals) for _, vals in rows])
    spacing = (min(b - a for a, b in zip(columns, columns[1:]))
               if len(columns) > 1 else 120.0)

    headers = [[] for _ in columns]
    below, k, taken = lines[start], start - 1, 0
    best = (0, [None] * len(columns), k, below)
    while k >= 0 and taken < 4:
        line = lines[k]
        if below['y0'] - line['y1'] > 3.0 * max(below['h'], line['h']):
            break
        if _parse_stat_line(line):
            break
        cells = _header_cells(line)
        placed = [(idx, text) for idx, dist, text in
                  ((*_nearest(columns, x), text) for x, text in cells)
                  if dist <= spacing / 2.0]
        if not placed:
            break
        for idx, text in placed:
            headers[idx].insert(0, text)
        below = line
        k -= 1
        taken += 1
        # keep the header depth that resolves the most columns - one line too
        # many would glue the table title onto a column label
        keys = [_row_key(' '.join(h)) for h in headers]
        score = sum(1 for key in keys if key)
        if score > best[0]:
            best = (score, keys, k, below)

    _, col_keys, k, below = best
    if not all(key in col_keys for key in config.REQUIRED_ROW_KEYS):
        return None, i + 1

    labels = [label for label, _ in rows]
    out = {key: [None] * len(rows) for key in col_keys if key}
    for r, (_, vals) in enumerate(rows):
        for w in vals:
            idx, _ = _nearest(columns, (w[0] + w[2]) / 2.0)
            if col_keys[idx]:
                out[col_keys[idx]][r] = w[4]
    return {'columns': labels, 'rows': out,
            'title': _title_above(lines, k, below), 'flipped': True}, end


def _build_block(lines, start, end):
    """Turn lines[start:end] (consecutive statistic rows) plus the header lines
    above them into {'columns': [header text], 'rows': {key: [values]}}."""
    stat_rows = [_parse_stat_line(lines[i]) for i in range(start, end)]
    columns = _cluster_columns(stat_rows)
    spacing = (min(b - a for a, b in zip(columns, columns[1:]))
               if len(columns) > 1 else 120.0)

    # header lines: walk upwards while the line still looks like a column header
    headers = [[] for _ in columns]
    below = lines[start]
    i, taken = start - 1, 0
    while i >= 0 and taken < 5:
        line = lines[i]
        if below['y0'] - line['y1'] > 3.0 * max(below['h'], line['h']):
            break
        if _parse_stat_line(line) or not _looks_like_header(line):
            break
        for x, text in _header_cells(line):
            idx, dist = _nearest(columns, x)
            if dist <= spacing / 2.0:
                headers[idx].insert(0, text)
        below = line
        i -= 1
        taken += 1

    # the line just above the header (if close enough) is the table title
    title = _title_above(lines, i, below)

    rows = {}
    for key, values in stat_rows:
        cells = [None] * len(columns)
        for w in values:
            idx, _ = _nearest(columns, (w[0] + w[2]) / 2.0)
            cells[idx] = w[4]
        rows[key] = cells
    return {'columns': [' '.join(h) for h in headers], 'rows': rows, 'title': title}


def _blocks_from(lines, i, stop):
    """Yield (block, next_index) for every statistics table in lines[i:].
    stop(line) -> True ends the scan (StopIteration)."""
    while i < len(lines):
        line = lines[i]
        if stop is not None and stop(line):
            return
        if _parse_stat_line(line):
            # consume consecutive statistic rows (a repeated key = new table)
            seen, j = set(), i
            while j < len(lines):
                p = _parse_stat_line(lines[j])
                if not p or p[0] in seen:
                    break
                seen.add(p[0])
                j += 1
            if all(k in seen for k in config.REQUIRED_ROW_KEYS):
                yield _build_block(lines, i, j), j
            i = j
        elif _parse_period_line(line):
            block, j = _build_flipped_block(lines, i)
            if block is not None:
                yield block, j
            i = max(j, i + 1)
        else:
            i += 1


def _collect_blocks(src, anchor_page, anchor_line, stop_at_marker):
    """Collect statistic tables after the anchor.  Returns (blocks, pages)."""
    blocks, pages = [], []
    margin_x = src.lines(anchor_page)[anchor_line]['x0']
    last_page = min(len(src.doc) - 1, anchor_page + config.MAX_PAGES_AFTER_ANCHOR)
    found_quarters = False
    last_title = ''
    hit_marker = []

    def stop(line):
        if stop_at_marker and _is_marker_line(line, margin_x):
            hit_marker.append(True)
            return True
        return False

    for pno in range(anchor_page, last_page + 1):
        lines = src.lines(pno)
        start = anchor_line + 1 if pno == anchor_page else 0
        for block, _ in _blocks_from(lines, start, stop):
            # an untitled table continues the titled one before it
            # ("Target Rate": FOMC-meeting table, then the quarterly table)
            if block['title']:
                last_title = block['title']
            else:
                block['title'] = last_title
            has_q = _has_quarters([block])
            if not stop_at_marker and found_quarters and not has_q:
                return blocks, pages          # past the target tables
            found_quarters = found_quarters or has_q
            blocks.append(block)
            if pno + 1 not in pages:
                pages.append(pno + 1)
        if hit_marker:
            break
    return blocks, pages


def _fuzzy_anchors(src):
    """Candidate anchors for a reworded question: (page, line) of every block
    of lines that contains all keywords of one config.ANCHOR_KEYWORD_SETS set."""
    out, n = [], config.ANCHOR_WINDOW_LINES

    def window(lines, i):
        return ' '.join(' '.join(l['text'] for l in lines[i:i + n]).lower().split())

    for pno in range(len(src.doc)):
        lines = src.lines(pno)
        i = 0
        while i < len(lines):
            text = window(lines, i)
            sets = [ks for ks in config.ANCHOR_KEYWORD_SETS if all(k in text for k in ks)]
            if not sets:
                i += 1
                continue
            # tighten: move down to the last line from which a set still matches,
            # i.e. the line where the question really starts
            j = i
            while j + 1 < len(lines):
                nxt = window(lines, j + 1)
                if not any(all(k in nxt for k in ks) for ks in sets):
                    break
                j += 1
            out.append((pno, j))
            i = j + n
    return out


def _title_scan(src):
    """No usable question: every table in the document with quarterly columns
    whose title contains one of config.TABLE_TITLE_KEYWORDS."""
    blocks, pages = [], []
    for pno in range(len(src.doc)):
        last_title = ''
        for block, _ in _blocks_from(src.lines(pno), 0, None):
            if block['title']:
                last_title = block['title']
            else:
                block['title'] = last_title
            title = block['title'].lower()
            if _has_quarters([block]) and any(k in title for k in config.TABLE_TITLE_KEYWORDS):
                blocks.append(block)
                if pno + 1 not in pages:
                    pages.append(pno + 1)
    return blocks, pages


def _locate_tables(doc, mode):
    """Find the target tables with one word source ('text' or 'ocr').
    Returns (anchor_page, blocks, pages, located_by); blocks is [] when nothing
    usable was found.  located_by: 'question' | 'reworded question' | 'table title'.
    """
    src = _Words(doc, mode)

    # 1. exact question text
    anchor = _find_anchor(src)
    if anchor is not None:
        anchor_page, anchor_line = anchor
        blocks, pages = _collect_blocks(src, anchor_page, anchor_line, True)
        if not _has_quarters(blocks):
            logger.info(f"[{mode}] no quarterly columns before the next question "
                        f"marker - rescanning without the marker boundary")
            blocks, pages = _collect_blocks(src, anchor_page, anchor_line, False)
        if _has_quarters(blocks):
            return anchor_page, blocks, pages, 'question'

    # 2. reworded question (keyword sets) - must be followed by the table
    for pno, li in _fuzzy_anchors(src):
        blocks, pages = _collect_blocks(src, pno, li, True)
        if _has_quarters(blocks):
            logger.warning(
                f"[{mode}] exact question text not usable - located the table by "
                f"keywords on page {pno + 1}: '{src.lines(pno)[li]['text'][:80]}'. "
                f"Add the new wording to config.ANCHOR_PHRASES.")
            return pno, blocks, pages, 'reworded question'

    # 3. table title anywhere in the document
    blocks, pages = _title_scan(src)
    if blocks:
        logger.warning(
            f"[{mode}] question not found - located the table by its title "
            f"'{blocks[0]['title']}' on page(s) {pages}. Please verify.")
        return pages[0] - 1, blocks, pages, 'table title'

    return (anchor[0] if anchor is not None else None), [], [], None


# ── Release info (first page) ─────────────────────────────────────────────────

def _release_info(doc):
    """Read the "Received by" date and the survey label (e.g. OCTOBER 2026)
    from the first page.  Some PDFs carry stale hidden template text, so when
    several dates are present the most recent one wins."""
    text = ' '.join(doc[0].get_text().split()) if len(doc) else ''
    if len(doc) and not re.search(config.RECEIVED_BY_PATTERN, text, re.I)             and len(text) < 200 and config.OCR_FALLBACK_ENABLED and _tesseract_ready():
        # cover page is an image (seen in May 2023) -> read it by OCR
        try:
            lines = _build_lines(_ocr_words(doc[0]), uniform=True)
            text = ' '.join(l['text'] for l in lines)
            logger.info("Cover page has no text layer - release info read by OCR")
        except Exception as exc:
            logger.warning(f"Cover page OCR failed: {exc}")
    received, pos = None, len(text)
    for m in re.finditer(config.RECEIVED_BY_PATTERN, text, re.I):
        mm, dd, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if yy < 100:
            yy += 2000
        try:
            d = date(yy, mm, dd)
        except ValueError:
            continue
        if received is None or d > received:
            received, pos = d, m.start()
    label = None
    month_re = (r'\b(' + '|'.join(config.MONTHS) + r')(?:\s*/\s*[a-z]+)?\s+((?:19|20)\d{2})\b')
    for m in re.finditer(month_re, text[:pos], re.I):
        label = ' '.join(m.group(0).split()).upper()     # last one before the date
    return received, label


# ── Public entry point ────────────────────────────────────────────────────────

def extract(pdf_path):
    """Extract the quarterly modal-forecast rows from a Results PDF.
    Raises ValueError when the table cannot be located."""
    logger.info(f"Extracting: {pdf_path}")
    doc = fitz.open(pdf_path)
    try:
        received_by, survey_label = _release_info(doc)
        logger.info(f"Survey: {survey_label} | received by: {received_by} | pages: {len(doc)}")

        method = 'text'
        anchor_page, blocks, pages, located_by = _locate_tables(doc, 'text')

        if not blocks and config.OCR_FALLBACK_ENABLED:
            # Text layer unusable (some releases embed fonts whose digits and
            # capitals cannot be decoded) -> read the rendered page instead.
            why = ('anchor question not found' if anchor_page is None
                   else f'anchor on page {anchor_page + 1} but table text not readable')
            if _tesseract_ready():
                logger.warning(f"Text layer: {why} - switching to OCR")
                method = 'ocr'
                ocr_anchor, blocks, pages, located_by = _locate_tables(doc, 'ocr')
                anchor_page = ocr_anchor if ocr_anchor is not None else anchor_page
            else:
                logger.warning(f"Text layer: {why}; OCR fallback unavailable "
                               f"(pytesseract / tesseract not installed)")

        if anchor_page is None:
            raise ValueError(
                "Target table not found: no question matching config.ANCHOR_PHRASES / "
                "ANCHOR_KEYWORD_SETS and no table titled like config.TABLE_TITLE_KEYWORDS")
        if not blocks:
            raise ValueError(
                f"Anchor found on page {anchor_page + 1} but no table with "
                f"quarterly columns follows it")

        rows, others = _merge_blocks(blocks)
    finally:
        doc.close()

    if len(rows) < config.MIN_QUARTERS_EXPECTED:
        raise ValueError(f"Only {len(rows)} quarterly column(s) found")
    _sanity_check(rows)

    logger.info(f"[{method}] tables on page(s) {pages}: {len(blocks)} table(s), "
                f"{len(rows)} quarterly column(s): "
                f"{rows[0]['period']} .. {rows[-1]['period']}")
    if others:
        logger.info(f"Non-quarterly columns ignored: {others}")
    return {
        'rows': rows,
        'received_by': received_by,
        'survey_label': survey_label,
        'anchor_page': anchor_page + 1,
        'table_pages': pages,
        'other_columns': others,
        'method': method,
        'located_by': located_by,
    }


def _sanity_check(rows):
    """25th <= median <= 75th must hold; anything else means a mis-read."""
    for r in rows:
        vals = [r.get('p25'), r.get('median'), r.get('p75')]
        present = [v for v in vals if v is not None]
        if present != sorted(present):
            raise ValueError(
                f"{r['period']}: percentiles out of order {vals} - table mis-read")
        if all(r.get(c['row_key']) is None for c in config.COLUMNS):
            raise ValueError(f"{r['period']}: column has no values")


def _has_quarters(blocks):
    return any(_classify_header(h)[0] in ('quarter', 'half')
               for b in blocks for h in b['columns'])


def _merge_blocks(blocks):
    """Merge every table into one chronological list of quarterly rows."""
    kinds = {c['row_key']: c['kind'] for c in config.COLUMNS}
    lo, hi = config.RATE_VALUE_RANGE
    by_period, others = {}, []

    # When the same quarter appears in several tables (2014 layout: "Top of
    # Target Range" / "Bottom of Target Range" / "Target Rate"), the table
    # whose title matches config.PREFERRED_TABLE_TITLES wins; otherwise the
    # first table wins.
    def _preferred(b):
        t = b.get('title', '').lower()
        return any(k in t for k in config.PREFERRED_TABLE_TITLES)
    blocks = sorted(blocks, key=lambda b: 0 if _preferred(b) else 1)

    for block in blocks:
        for ci, header in enumerate(block['columns']):
            cls = _classify_header(header)
            if cls[0] == 'quarter':
                year, q = cls[1], cls[2]
            elif cls[0] == 'half':
                year, q = cls[1], config.HALF_TO_QUARTER[cls[2]]
                logger.info(f"Half-year column '{header}' stored as {year}-Q{q}")
            else:
                others.append(header if header else '(no header)')
                continue

            period = config.PERIOD_FORMAT.format(year=year, q=q)
            row = {'period': period, '_sort': (year, q)}
            for key, kind in kinds.items():
                raw = block['rows'].get(key, [None] * len(block['columns']))[ci]
                value = _to_number(raw, kind) if raw is not None else None
                if kind == 'rate' and value is not None and not lo <= value <= hi:
                    raise ValueError(
                        f"{period} {key}: value {value} outside plausible range "
                        f"{config.RATE_VALUE_RANGE} - wrong table?")
                row[key] = value
            if period in by_period:
                logger.info(f"{period} also found in table '{block.get('title', '')}' "
                            f"- keeping the one from '{by_period[period]['_title']}'")
                continue
            row['_title'] = block.get('title', '')
            by_period[period] = row

    rows = sorted(by_period.values(), key=lambda r: r['_sort'])
    for r in rows:
        del r['_sort'], r['_title']
    return rows, others
