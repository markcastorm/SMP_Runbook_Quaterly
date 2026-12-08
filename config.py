"""
config.py - settings for the SMP quarterly pipeline (FRBNY Survey of Market
Expectations / Survey of Market Participants).

Fixed output layout (headers, column order, META fields) and every keyword the
scraper and extractor use to find things at runtime are defined here.
"""

import os

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR     = os.path.dirname(os.path.abspath(__file__))
DOWNLOAD_DIR = os.path.join(BASE_DIR, 'downloads')
OUTPUT_DIR   = os.path.join(BASE_DIR, 'output')
LATEST_DIR   = os.path.join(OUTPUT_DIR, 'latest')
STATE_FILE   = os.path.join(BASE_DIR, 'state.json')

# ── Source ────────────────────────────────────────────────────────────────────
BASE_URL  = 'https://www.newyorkfed.org/markets/survey_market_participants'
SITE_ROOT = 'https://www.newyorkfed.org'

# ── Browser ───────────────────────────────────────────────────────────────────
HEADLESS_MODE    = True     # always True in Docker (no display)
WAIT_TIMEOUT     = 60       # seconds - page / element waits
DOWNLOAD_TIMEOUT = 120      # seconds - wait for the PDF to land on disk
PAGE_LOAD_WAIT   = (2.5, 4.5)   # random settle time after navigation
HUMAN_DELAY      = (0.6, 1.8)   # random pause between human-like actions
WINDOW_SIZE      = (1920, 1080)
USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)   # only used by the requests fallback; the browser keeps its own real UA

# ── Release selection / state tracking ────────────────────────────────────────
# TARGET_RELEASE: None  -> newest release that has a "Results" link.
#                 'YYYY-MM' (e.g. '2026-09') -> process that specific release.
TARGET_RELEASE    = None
# BULK_MODE: True  -> process EVERY release on the site that has a Results link
#                     and is not yet recorded in state.json (oldest first).
#                     First run = full back-history; later runs = only what is new.
#            False -> process only the newest release.
# (ignored when TARGET_RELEASE is set)
BULK_MODE         = True
# SKIP_IF_PROCESSED: True  -> releases already recorded in state.json are skipped;
#                             when nothing is left the run stops with "no new data".
#                    False -> always download + process (re-run / debugging).
SKIP_IF_PROCESSED = True
# A release that fails (download or extraction) is recorded under "failed" in
# state.json and retried on later runs until it has failed this many times.
MAX_FAILED_ATTEMPTS = 2
# Pause between two PDF downloads in a bulk run (seconds, random in range).
BULK_DOWNLOAD_DELAY = (1.0, 2.5)
# Parallel worker processes for PDF extraction when a run has several PDFs
# (downloads stay sequential - one human-like click at a time).
BULK_MAX_WORKERS    = 4

# ── Site discovery keywords (scraper) ─────────────────────────────────────────
# The releases table is located by the heading above it; headings are tried in
# order.  If no heading matches, any table having a "Results" column is used,
# and as a last resort every link on the page is scanned.
SECTION_HEADINGS = [
    'Survey of Market Expectations',
    'Survey of Market Participants',
]
# Column / link identification inside the releases table.
RESULTS_KEYWORDS = ['results', 'result', 'responses']
# Links to these are never a results document.
NON_DOCUMENT_EXTENSIONS = ('.xlsx', '.xls', '.csv', '.zip', '.xml', '.json')
# When one cell holds several "Results" links (older combined table: Primary
# Dealers + Market Participants), prefer links whose title/href contains one of
# these, and never take one containing an EXCLUDE keyword.
RESULTS_PREFER_KEYWORDS  = ['market expectations', 'market participants', 'sme', 'smp', '-mp', 'mp_']
RESULTS_EXCLUDE_KEYWORDS = ['primary dealers', 'spd', '-pd', 'pd_', 'questions']

# Older releases are collapsed behind a "Show More" control.  When a Results
# link exists in the page but is not visible, every visible link/button whose
# text contains one of these is clicked to reveal it.
EXPAND_KEYWORDS = ['show more', 'view more', 'show all', 'view all',
                   'load more', 'see more', 'expand', 'older', 'archive']

MONTHS = [
    'january', 'february', 'march', 'april', 'may', 'june',
    'july', 'august', 'september', 'october', 'november', 'december',
]

# ── PDF discovery keywords (extractor) ────────────────────────────────────────
# Anchor phrase(s): the question text that introduces the target tables.  Tried
# in order; matching is case/whitespace/punctuation-insensitive and works even
# when the phrase wraps across lines.
ANCHOR_PHRASES = [
    'Provide your estimate of the most likely outcome (i.e., the mode) for the target federal funds rate',
    'estimate of the most likely outcome (i.e., the mode) for the target federal funds rate',
    'most likely outcome (i.e., the mode) for the target federal funds rate',
    'most likely outcome for the target federal funds rate',
]
# How many pages after the anchor page may still hold the tables.
MAX_PAGES_AFTER_ANCHOR = 3

# Fallback 1 - the question was reworded: a block of ANCHOR_WINDOW_LINES
# consecutive lines containing ALL keywords of one set is treated as the
# anchor, provided a statistics table with quarterly columns follows it before
# the next numbered question.
ANCHOR_KEYWORD_SETS = [
    ['most likely', 'target', 'federal funds'],
    ['mode', 'target', 'federal funds'],
    ['modal', 'federal funds'],
    ['estimate', 'federal funds', 'quarters'],
    ['expect', 'target', 'federal funds', 'quarter'],
]
ANCHOR_WINDOW_LINES = 5
# Fallback 2 - no usable question at all: any statistics table in the document
# that has quarterly columns AND whose title contains one of these.
TABLE_TITLE_KEYWORDS = ['modal forecast', 'federal funds target rate',
                        'target rate', 'target range', 'federal funds rate']

# Row labels of the statistics table -> internal row key.  Regexes are applied
# to the normalised (lower-case, single-spaced) row label.
_PCT = r'(pctl|pct|percentile|%ile|%-ile|percent)'
ROW_LABEL_PATTERNS = [
    ('p25',         r'^(25\s*(th)?\s*' + _PCT + r'|' + _PCT + r'\s*25|p\s*25'
                    r'|(first|1st|lower|bottom)\s*quartile)'),
    ('median',      r'^(median|50\s*(th)?\s*' + _PCT + r'|' + _PCT + r'\s*50|p\s*50'
                    r'|(second|2nd|middle)\s*quartile)'),
    ('p75',         r'^(75\s*(th)?\s*' + _PCT + r'|' + _PCT + r'\s*75|p\s*75'
                    r'|(third|3rd|upper|top)\s*quartile)'),
    # leading "#" is often mis-read by OCR, so up to 2 stray characters are allowed
    ('respondents', r'^((#|n|no\.?|number|num\.?|count|total|\S{0,2})\s*(of\s*)?'
                    r'(respondents|responses|participants|observations|obs\.?)'
                    r'|n|count|sample\s*size)'),
]
# If one quarter shows up in several tables after the anchor, the table whose
# title contains one of these wins (2014 PDFs print "Top of Target Range",
# "Bottom of Target Range" and "Target Rate" tables for the same quarters).
PREFERRED_TABLE_TITLES = ['target rate', 'modal forecast']

# Rows that must be present for a block of lines to count as the stats table.
REQUIRED_ROW_KEYS = ['p25', 'median', 'p75']

# Column-header period recognition (applied to the header text of each column).
# Tried in order (4-digit years first).  A group named 'yy' is a 2-digit year.
_Y4 = r'(?P<year>(?:19|20)\d{2})'
_YY = r"(?P<yy>\d{2})"
_SEP = r"\s*[-:/.'\u2019 ]?\s*"
QUARTER_PATTERNS = [
    _Y4 + _SEP + r'Q\s*(?P<q>[1-4])\b',                    # 2027 Q3, 2027Q3, 2027:Q3
    r'\bQ\s*(?P<q>[1-4])' + _SEP + _Y4 + r'\b',            # Q3 2027, Q3-2027
    r'\b(?P<q>[1-4])\s*Q' + _SEP + _Y4 + r'\b',            # 3Q 2027, 3Q2027
    _Y4 + _SEP + r'(?P<q>[1-4])\s*Q\b',                    # 2027 3Q
    r'\bQ(?P<q>[1-4])' + _SEP + _YY + r'(?!\d)',            # Q3 27, Q3'27
    r'\b(?P<q>[1-4])Q' + _SEP + _YY + r'(?!\d)',            # 3Q27, 3Q'27
    r'\b(?P<qw>first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter\s+(?:of\s+)?' + _Y4,
    _Y4 + r'\s+(?P<qw>first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter',
]
HALF_YEAR_PATTERNS = [
    _Y4 + _SEP + r'H\s*(?P<h>[12])\b',                     # 2019 H1
    r'\bH\s*(?P<h>[12])' + _SEP + _Y4 + r'\b',             # H1 2019
    r'\b(?P<h>[12])\s*H' + _SEP + _Y4 + r'\b',             # 1H 2019
    _Y4 + _SEP + r'(?P<h>[12])\s*H\b',                     # 2019 1H
    r'\bH(?P<h>[12])' + _SEP + _YY + r'(?!\d)',             # H1 19
    r'\b(?P<h>[12])H' + _SEP + _YY + r'(?!\d)',             # 1H19
    r'\b(?P<hw>first|second|1st|2nd)\s+half\s+(?:of\s+)?' + _Y4,
]
ORDINAL_WORDS = {'first': 1, '1st': 1, 'second': 2, '2nd': 2,
                 'third': 3, '3rd': 3, 'fourth': 4, '4th': 4}
# Runbook rule: half-years are stored as quarters with gaps (H1 -> Q2, H2 -> Q4).
HALF_TO_QUARTER = {1: 2, 2: 4}

# OCR fallback - used only when the PDF text layer is unreadable (seen in the
# 2023 - mid-2025 releases, whose table fonts do not decode to text).
OCR_FALLBACK_ENABLED  = True
OCR_DPI               = 300
OCR_TESSERACT_CONFIG  = '--oem 3 --psm 11'    # sparse text: best for tables

# Release / survey dates printed on the first page of the PDF.
RECEIVED_BY_PATTERN = r'received\s+by\s*:?\s*(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{2,4})'

# Sanity limits - a parsed table outside these is rejected (wrong table).
MIN_QUARTERS_EXPECTED = 1
RATE_VALUE_RANGE      = (-5.0, 30.0)     # plausible fed funds rate, percent

# ── Output: ABSOLUTE layout (do not change unless the template changes) ───────
DATASET_NAME   = 'SMP'
FREQUENCY_CODE = 'Q'
OUTPUT_DATA_PREFIX = 'SMP_Q_DATA_'
OUTPUT_META_PREFIX = 'SMP_Q_META_'
OUTPUT_ZIP_PREFIX  = 'SMP_Q_'
OUTPUT_EXTENSION   = '.xls'          # runbook requirement: DATA + META in XLS
DATA_SHEET_NAME    = 'DATA'
META_SHEET_NAME    = 'META'
FILE_DATE_FORMAT   = '%Y%m%d'        # SMP_Q_DATA_YYYYMMDD
RUN_FOLDER_FORMAT  = '%Y%m%d_%H%M%S' # timestamped sub-folder per run

# First cell of header row 1 and header row 2 (above the period column).
# These are blank in the template and must stay exactly as they are.
HEADER_ROW1_FIRST_CELL = ''
HEADER_ROW2_FIRST_CELL = ''

# Column mapping, in the exact template order.
#   code        -> header row 1 (timeseries ID)
#   description -> header row 2 (identical in the META file)
#   row_key     -> which statistics row of the PDF table feeds the column
#   kind        -> 'rate' (percent, written as decimal number) | 'count' (integer)
COLUMNS = [
    {
        'code':        'SMP.TARGETRATE.25THPERCENTILE.Q',
        'description': 'Estimates of the most likely outcome, Target Rate, 25th Percentile, Quarterly',
        'row_key':     'p25',
        'kind':        'rate',
    },
    {
        'code':        'SMP.TARGETRATE.MEDIAN.Q',
        'description': 'Estimates of the most likely outcome, Target Rate, Median, Quarterly',
        'row_key':     'median',
        'kind':        'rate',
    },
    {
        'code':        'SMP.TARGETRATE.75THPERCENTILE.Q',
        'description': 'Estimates of the most likely outcome, Target Rate, 75th Percentile, Quarterly',
        'row_key':     'p75',
        'kind':        'rate',
    },
    {
        'code':        'SMP.TARGETRATE.NUMBEROFRESPONDENTS.Q',
        'description': 'Estimates of the most likely outcome, Target Rate, Number of Respondents, Quarterly',
        'row_key':     'respondents',
        'kind':        'count',
    },
]

PERIOD_FORMAT   = '{year}-Q{q}'      # 2027-Q3
NA_OUTPUT_VALUE = ''                 # source left the cell empty -> empty cell

# ── META file (absolute) ──────────────────────────────────────────────────────
META_COLUMNS = [
    'CODE', 'CODE_MNEMONIC', 'DESCRIPTION',
    'FREQUENCY', 'MULTIPLIER', 'AGGREGATION_TYPE',
    'UNIT_TYPE', 'DATA_TYPE', 'DATA_UNIT',
    'SEASONALLY_ADJUSTED', 'ANNUALIZED', 'STATE',
    'PROVIDER_MEASURE_URL', 'PROVIDER', 'SOURCE',
    'SOURCE_DESCRIPTION', 'COUNTRY', 'DATASET', 'LAST_RELEASE_DATE',
]

META_STATIC = {
    'FREQUENCY':            'Q',
    'MULTIPLIER':           0,
    'AGGREGATION_TYPE':     'END_OF_PERIOD',
    'UNIT_TYPE':            'LEVEL',
    'DATA_TYPE':            'PERCENT',
    'DATA_UNIT':            'PERCENT',
    'SEASONALLY_ADJUSTED':  'NSA',
    'ANNUALIZED':           False,
    'STATE':                'ACTIVE',
    'PROVIDER_MEASURE_URL': BASE_URL,
    'PROVIDER':             'AfricaAI',
    'SOURCE':               'FRBNY',
    'SOURCE_DESCRIPTION':   'Federal Reserve Bank of New York',
    'COUNTRY':              'USA',
    'DATASET':              DATASET_NAME,
}
# Per-kind overrides (the respondents column is a count, not a percentage).
META_KIND_OVERRIDES = {
    'count': {'DATA_TYPE': 'COUNT', 'DATA_UNIT': 'NUMBER'},
}

# LAST_RELEASE_DATE rule (runbook): nearest business day one month after the
# "Received by" date printed in the report, at 10:00:00.
LAST_RELEASE_MONTH_OFFSET = 1
LAST_RELEASE_TIME         = '10:00:00'
