"""
scraper.py - find survey "Results" PDFs on the FRBNY page and download them.

Opens the page in undetected Chrome + selenium-stealth, reads the releases from
the page HTML, picks the ones not yet in state.json and downloads each PDF by
clicking its Results link into downloads/<run>/<YYYY-MM>/.

Public: download(), discover_releases(), load_state(), mark_processed(),
        mark_failed(), get_chrome_version()
"""

import json
import logging
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

import config

logger = logging.getLogger(__name__)

_MONTH_NUM = {m: i + 1 for i, m in enumerate(config.MONTHS)}
_MONTH_NUM.update({m[:3]: i + 1 for i, m in enumerate(config.MONTHS)})
_MONTH_NUM['sept'] = 9
_MONTH_RE = re.compile(
    r'(?<![a-z])(' + '|'.join(sorted(_MONTH_NUM, key=len, reverse=True)) + r')(?![a-z])', re.I)
_YEAR_RE = re.compile(r'(?<!\d)((?:19|20)\d{2})(?!\d)')


# ── Small helpers ─────────────────────────────────────────────────────────────

def _pause(rng=None):
    lo, hi = rng or config.HUMAN_DELAY
    time.sleep(random.uniform(lo, hi))


def get_chrome_version():
    """Chrome major version: registry on Windows, CLI on Linux/Docker."""
    if sys.platform == 'win32':
        try:
            import winreg
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    key = winreg.OpenKey(hive, r'Software\Google\Chrome\BLBeacon')
                    return int(winreg.QueryValueEx(key, 'version')[0].split('.')[0])
                except OSError:
                    continue
        except Exception:
            pass
    for cmd in ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser'):
        try:
            out = subprocess.check_output([cmd, '--version'], stderr=subprocess.DEVNULL).decode()
            m = re.search(r'(\d+)\.\d+', out)
            if m:
                return int(m.group(1))
        except Exception:
            continue
    return None


def _build_driver(download_dir):
    import undetected_chromedriver as uc
    from selenium_stealth import stealth

    opts = uc.ChromeOptions()
    if config.HEADLESS_MODE:
        opts.add_argument('--headless=new')
    opts.add_argument('--no-sandbox')
    opts.add_argument('--disable-dev-shm-usage')
    opts.add_argument('--window-size=%d,%d' % config.WINDOW_SIZE)
    opts.add_argument('--lang=en-US,en;q=0.9')
    # Stop Chrome's own background fetches (component / model updates): with a
    # custom download folder they land next to our PDF as multi-MB junk files.
    opts.add_argument('--disable-component-update')
    opts.add_argument('--disable-background-networking')
    opts.add_argument('--no-first-run')
    opts.add_argument('--no-default-browser-check')
    opts.add_experimental_option('prefs', {
        'download.default_directory': download_dir,
        'download.prompt_for_download': False,
        'download.directory_upgrade': True,
        'plugins.always_open_pdf_externally': True,   # download, don't open the viewer
        'safebrowsing.enabled': True,
    })

    kwargs = {'options': opts, 'use_subprocess': True}
    version = get_chrome_version()
    if version:
        kwargs['version_main'] = version
    logger.info(f"Launching Chrome (version={version or 'auto'}, "
                f"headless={config.HEADLESS_MODE})")
    driver = uc.Chrome(**kwargs)
    # uc's __del__ calls quit() again at interpreter exit -> harmless but noisy
    # "OSError: [WinError 6]" on Windows.  We always quit explicitly.
    try:
        uc.Chrome.__del__ = lambda self: None
    except Exception:
        pass

    stealth(
        driver,
        languages=['en-US', 'en'],
        vendor='Google Inc.',
        platform='Win32',
        webgl_vendor='Intel Inc.',
        renderer='Intel Iris OpenGL Engine',
        fix_hairline=True,
    )
    driver.set_page_load_timeout(config.WAIT_TIMEOUT)
    # headless Chrome needs explicit permission to download
    driver.execute_cdp_cmd('Page.setDownloadBehavior',
                           {'behavior': 'allow', 'downloadPath': download_dir})
    return driver


def _human_scroll_page(driver):
    """Scroll down in a few uneven steps, like someone skimming the page."""
    try:
        height = driver.execute_script('return document.body.scrollHeight') or 2000
        pos = 0
        for _ in range(random.randint(2, 4)):
            pos += random.randint(250, 600)
            driver.execute_script('window.scrollTo({top: arguments[0], behavior: "smooth"});',
                                  min(pos, height))
            _pause((0.4, 1.0))
    except Exception:
        pass


# ── Release discovery (pure HTML -> list of releases) ─────────────────────────

def _text(el):
    return ' '.join(el.get_text(' ', strip=True).split()) if el is not None else ''


def _table_heading(table):
    """Nearest heading-like element before the table."""
    for el in table.find_all_previous(True):
        if el.find('table') is not None:
            continue
        cls = ' '.join(el.get('class') or []).lower()
        is_heading = (el.name in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6')
                      or any(k in cls for k in ('subhead', 'heading', 'title')))
        if is_heading:
            t = _text(el)
            if 0 < len(t) <= 150:
                return t
    return ''


def _is_results_link(a, pdf_only=False):
    """True when the link points at a survey Results document.
    pdf_only=False also accepts a Results link that is not a direct .pdf (for
    example a viewer page) - the download step then digs the PDF out of it."""
    href = (a.get('href') or '').strip()
    low = href.lower()
    if not href or low.startswith(('#', 'javascript:', 'mailto:', 'tel:')):
        return False
    path = urlparse(href).path.lower()
    if path.endswith(config.NON_DOCUMENT_EXTENSIONS):
        return False
    is_pdf = '.pdf' in low
    if pdf_only and not is_pdf:
        return False
    text, title = _text(a).lower(), (a.get('title') or '').lower()
    name = os.path.basename(path)
    if text in ('questions', 'data') or 'question' in title:
        return False
    if is_pdf:
        return any(k in text or k in title or k in name for k in config.RESULTS_KEYWORDS)
    # not a direct PDF: only trust the visible link text / title
    return any(text == k or text.startswith(k + ' ') or k in title
               for k in config.RESULTS_KEYWORDS)


def _is_document_link(a):
    """A link that could be a document at all (used inside a Results column)."""
    href = (a.get('href') or '').strip()
    low = href.lower()
    if not href or low.startswith(('#', 'javascript:', 'mailto:', 'tel:')):
        return False
    if urlparse(href).path.lower().endswith(config.NON_DOCUMENT_EXTENSIONS):
        return False
    return _text(a).lower() not in ('questions', 'data')


def _link_score(a):
    """Higher = more likely the survey we want (not Primary Dealers)."""
    blob = ' '.join([(a.get('title') or ''), os.path.basename(a.get('href') or ''),
                     _text(a)]).lower()
    if any(k in blob for k in config.RESULTS_EXCLUDE_KEYWORDS):
        return -1
    return 1 + sum(1 for k in config.RESULTS_PREFER_KEYWORDS if k in blob)


def _month_year_from(*texts):
    """First (month, year) that can be read out of the given strings - month
    names ("October 2026", "oct-2026") or numeric dates (10/19/2026, 2026-10)."""
    month = year = None
    for t in texts:
        if not t:
            continue
        if month is None:
            m = _MONTH_RE.search(t)
            if m:
                month = _MONTH_NUM[m.group(1).lower()]
            else:
                d = (re.search(r'(?<!\d)(?P<m>\d{1,2})[/.](?:\d{1,2}[/.])?(?P<y>(?:19|20)\d{2})(?!\d)', t)
                     or re.search(r'(?<!\d)(?P<y>(?:19|20)\d{2})[-/.](?P<m>\d{1,2})(?!\d)', t))
                if d and 1 <= int(d.group('m')) <= 12:
                    month = int(d.group('m'))
                    if year is None:
                        year = int(d.group('y'))
        if year is None:
            y = _YEAR_RE.search(t)
            if y:
                year = int(y.group(1))
    return month, year


def _make_release(year, month, a, row_label=''):
    href = a.get('href') or ''
    return {
        'key':   f'{year:04d}-{month:02d}',
        'year':  year,
        'month': month,
        'label': f'{config.MONTHS[month - 1].capitalize()} {year}',
        'row_label': row_label,
        'url':   urljoin(config.SITE_ROOT, href),
        'href':  href,
        'title': a.get('title') or _text(a),
    }


def _parse_table(table):
    """Return (releases, pending_labels) for one releases table."""
    releases, pending = [], []
    head_cells = [_text(c).lower() for c in table.select('thead th, thead td')]
    if not head_cells:                       # header row without <thead>
        first_row = table.find('tr')
        if first_row is not None and first_row.find('th') is not None:
            head_cells = [_text(c).lower()
                          for c in first_row.find_all(['th', 'td'], recursive=False)]
    results_cols = [i for i, h in enumerate(head_cells)
                    if any(k in h for k in config.RESULTS_KEYWORDS)]
    # one-table-per-year layout: the year is in the heading above the table
    year = None
    heading = _table_heading(table)
    if re.fullmatch(r'\D{0,20}(?:19|20)\d{2}\D{0,20}', heading):
        year = int(_YEAR_RE.search(heading).group(1))

    body_rows = table.select('tbody tr') or table.find_all('tr')
    for tr in body_rows:
        cells = tr.find_all(['td', 'th'], recursive=False)
        if not cells:
            continue
        first = _text(cells[0])
        # year header row: a row that is nothing but a 4-digit year
        if re.fullmatch(r'(?:19|20)\d{2}', _text(tr)):
            year = int(_text(tr))
            continue
        if cells[0].name == 'th' and tr.find_parent('thead') is not None:
            continue

        links = [a for a in tr.find_all('a', href=True) if _is_results_link(a)]
        # prefer links sitting in a column headed "Results" - there, any document
        # link counts even if its own text says nothing ("Download", "PDF")
        in_col = [a for i in results_cols if i < len(cells)
                  for a in cells[i].find_all('a', href=True) if _is_document_link(a)]
        candidates = sorted(in_col or links, key=_link_score, reverse=True)
        candidates = [a for a in candidates if _link_score(a) > 0]

        m_first, y_cell = _month_year_from(first)
        if not candidates:
            if m_first and (y_cell or year):
                pending.append({'year': y_cell or year, 'month': m_first,
                                'label': first if y_cell else f'{first} {year}'})
            continue

        a = candidates[0]
        name = os.path.basename(urlparse(a['href']).path)
        month, y2 = _month_year_from(first, a.get('title'), name)
        _, y_first = _month_year_from(first)       # "October 2026" in the cell
        _, y_title = _month_year_from(a.get('title'))
        _, y_href = _month_year_from(a['href'])
        row_year = y_first or year or y_title or y_href or y2
        if not (month and row_year):
            logger.debug(f"Skipping row (no month/year): '{first}' -> {a['href']}")
            continue
        releases.append(_make_release(row_year, month, a, first))
    return releases, pending


def _parse_loose_links(soup):
    """Last resort: no usable table - read every Results PDF link on the page."""
    releases = []
    for a in soup.find_all('a', href=True):
        if not _is_results_link(a, pdf_only=True) or _link_score(a) <= 0:
            continue
        name = os.path.basename(urlparse(a['href']).path)
        month, year = _month_year_from(a.get('title'), name, a['href'], _text(a.parent))
        if month and year:
            releases.append(_make_release(year, month, a))
    return releases


def discover_releases(html):
    """Parse the page HTML into (releases newest-first, pending labels).
    'pending' = rows newer than the newest release that have no Results yet."""
    soup = BeautifulSoup(html, 'html.parser')
    tables = soup.find_all('table')
    logger.info(f"Page has {len(tables)} table(s)")

    ranked = []
    for idx, table in enumerate(tables):
        heading = _table_heading(table)
        rank = next((i for i, h in enumerate(config.SECTION_HEADINGS)
                     if h.lower() in heading.lower()), None)
        head = ' '.join(_text(c).lower() for c in table.select('thead th, thead td, tr th'))
        has_results = (any(_is_results_link(a) for a in table.find_all('a', href=True))
                       or any(k in head for k in config.RESULTS_KEYWORDS))
        logger.info(f"  table {idx}: heading='{heading}' "
                    f"section_match={'yes' if rank is not None else 'no'} "
                    f"results_links={'yes' if has_results else 'no'}")
        if has_results:
            ranked.append((rank if rank is not None else len(config.SECTION_HEADINGS), idx, table))
    ranked.sort(key=lambda t: (t[0], t[1]))

    releases, pending, seen = [], [], set()
    for rank, idx, table in ranked:
        rel, pend = _parse_table(table)
        logger.info(f"  table {idx}: {len(rel)} release(s) with results, "
                    f"{len(pend)} awaiting results")
        for r in rel:
            if r['key'] not in seen:          # earlier (better ranked) table wins
                seen.add(r['key'])
                releases.append(r)
        pending.extend(pend)

    if not releases:
        logger.warning("No releases found in tables - scanning all page links")
        for r in _parse_loose_links(soup):
            if r['key'] not in seen:
                seen.add(r['key'])
                releases.append(r)

    releases.sort(key=lambda r: (r['year'], r['month']), reverse=True)
    # only rows newer than the newest published release are really "pending"
    newest = (releases[0]['year'], releases[0]['month']) if releases else (0, 0)
    pending = [p['label'] for p in pending if (p['year'], p['month']) > newest]
    return releases, pending


# ── State tracking ────────────────────────────────────────────────────────────

def load_state():
    if os.path.exists(config.STATE_FILE):
        try:
            with open(config.STATE_FILE, encoding='utf-8') as fh:
                state = json.load(fh)
            if isinstance(state, dict):
                state.setdefault('processed', {})
                state.setdefault('failed', {})
                return state
        except Exception as exc:
            logger.warning(f"state.json unreadable ({exc}) - starting fresh")
    return {'processed': {}, 'failed': {}}


def _save_state(state):
    tmp = config.STATE_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    os.replace(tmp, config.STATE_FILE)


def mark_processed(release, **info):
    """Record a release as downloaded + processed so it is never fetched twice."""
    state = load_state()
    entry = {
        'label': release['label'],
        'url': release['url'],
        'processed_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    entry.update(info)
    state['processed'][release['key']] = entry
    state['failed'].pop(release['key'], None)
    state['last_release'] = max(state['processed'])
    _save_state(state)
    logger.info(f"State updated: {release['key']} recorded as processed")


def mark_failed(release, error):
    """Record a failed release; it is retried until MAX_FAILED_ATTEMPTS."""
    state = load_state()
    prev = state['failed'].get(release['key'], {})
    state['failed'][release['key']] = {
        'label': release['label'],
        'url': release['url'],
        'error': str(error)[:500],
        'attempts': int(prev.get('attempts', 0)) + 1,
        'failed_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    _save_state(state)
    logger.warning(f"State updated: {release['key']} recorded as FAILED "
                   f"(attempt {state['failed'][release['key']]['attempts']})")


def _select_releases(releases):
    """Decide which releases this run must download (oldest first)."""
    state = load_state()
    done, failed = state['processed'], state['failed']

    def wanted(r):
        if not config.SKIP_IF_PROCESSED:
            return True
        if r['key'] in done:
            return False
        if int(failed.get(r['key'], {}).get('attempts', 0)) >= config.MAX_FAILED_ATTEMPTS:
            logger.info(f"Skipping {r['label']}: failed "
                        f"{failed[r['key']]['attempts']} time(s) - "
                        f"{failed[r['key']].get('error', '')[:90]}")
            return False
        return True

    if config.TARGET_RELEASE:
        match = [r for r in releases if r['key'] == config.TARGET_RELEASE]
        if not match:
            raise RuntimeError(
                f"TARGET_RELEASE={config.TARGET_RELEASE} not found on the page "
                f"(available: {[r['key'] for r in releases[:12]]} ...)")
        pool = match
        if config.SKIP_IF_PROCESSED and match[0]['key'] in done:
            pool = []
    elif config.BULK_MODE:
        pool = [r for r in releases if wanted(r)]
    else:
        pool = [r for r in releases[:1] if wanted(r)]
    return sorted(pool, key=lambda r: (r['year'], r['month']))


# ── Download ──────────────────────────────────────────────────────────────────

def _is_pdf(path):
    try:
        with open(path, 'rb') as fh:
            return fh.read(5) == b'%PDF-'
    except OSError:
        return False


def _wait_for_pdf(download_dir, before, timeout):
    """Wait until a new, complete PDF appears in download_dir."""
    end = time.time() + timeout
    while time.time() < end:
        names = set(os.listdir(download_dir))
        # Chrome writes "<name>.crdownload" and renames it when finished, so a
        # new *.pdf with a stable size is complete.  Unrelated partial files
        # (browser background downloads) are deliberately ignored.
        for name in sorted(n for n in names - before if n.lower().endswith('.pdf')):
            path = os.path.join(download_dir, name)
            try:
                size = os.path.getsize(path)
                time.sleep(0.7)
                if size > 0 and size == os.path.getsize(path) and _is_pdf(path):
                    return path
            except OSError:
                continue
        time.sleep(0.5)
    return None


def _tidy_run_dir(run_dir, keep=None):
    """Remove everything from the run folder except the PDFs we wanted (keep =
    list of paths); remove the folder itself when nothing was downloaded."""
    import shutil
    if not os.path.isdir(run_dir):
        return
    if not keep:
        shutil.rmtree(run_dir, ignore_errors=True)
        return
    keep = {os.path.abspath(k) for k in keep}
    keep_dirs = {os.path.dirname(k) for k in keep}
    for name in os.listdir(run_dir):
        path = os.path.abspath(os.path.join(run_dir, name))
        if path in keep or path in keep_dirs:
            continue
        try:
            shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
            logger.debug(f"Removed stray file from download folder: {name}")
        except OSError:
            pass


def _click_like_a_human(driver, element):
    from selenium.webdriver.common.action_chains import ActionChains
    driver.execute_script(
        'arguments[0].scrollIntoView({behavior: "smooth", block: "center"});', element)
    _pause()
    size = element.size or {}
    off_x = random.randint(-3, 3) if size.get('width', 0) > 10 else 0
    off_y = random.randint(-2, 2) if size.get('height', 0) > 8 else 0
    actions = ActionChains(driver)
    actions.move_to_element_with_offset(element, off_x, off_y)
    actions.pause(random.uniform(0.25, 0.8))
    actions.click()
    actions.perform()


def _find_link_element(driver, release, visible_only=True):
    """The <a> for this release in the live DOM (None if absent / hidden)."""
    from selenium.webdriver.common.by import By
    href = release['href']
    hidden = None
    for a in driver.find_elements(By.CSS_SELECTOR, 'a[href]'):
        try:
            raw = a.get_attribute('href') or ''
            if raw == release['url'] or raw.endswith(href):
                if a.is_displayed():
                    return a
                hidden = hidden or a
        except Exception:
            continue
    return None if visible_only else hidden


def _reveal_hidden_rows(driver):
    """Click every visible "Show More"-style control (config.EXPAND_KEYWORDS).
    Returns the number of controls clicked."""
    from selenium.webdriver.common.by import By
    clicked = 0
    for el in driver.find_elements(By.CSS_SELECTOR, 'a, button, [role="button"]'):
        try:
            text = ' '.join((el.text or '').split()).lower()
            if not text or len(text) > 40 or not el.is_displayed():
                continue
            if any(k in text for k in config.EXPAND_KEYWORDS):
                logger.info(f"Expanding hidden rows: clicking '{text}'")
                try:
                    _click_like_a_human(driver, el)
                except Exception:
                    driver.execute_script('arguments[0].click();', el)
                clicked += 1
                _pause()
        except Exception:
            continue
    return clicked


def _download_via_click(driver, release, download_dir):
    element = _find_link_element(driver, release)
    if element is None and _find_link_element(driver, release, visible_only=False) is not None:
        # link exists but is collapsed (older years) -> expand like a user would
        for _ in range(3):
            if not _reveal_hidden_rows(driver):
                break
            element = _find_link_element(driver, release)
            if element is not None:
                break
    js_only = False
    if element is None:
        element = _find_link_element(driver, release, visible_only=False)
        js_only = element is not None
    if element is None:
        logger.warning("Results link element not found in the live DOM")
        return None

    before = set(os.listdir(download_dir))
    handles = list(driver.window_handles)
    if js_only:
        logger.warning("Results link stays hidden - clicking it via script")
        driver.execute_script('arguments[0].click();', element)
    else:
        logger.info(f"Clicking '{_safe(element.text)}' link for {release['label']}")
        try:
            _click_like_a_human(driver, element)
        except Exception as exc:
            logger.warning(f"Human-like click failed ({str(exc)[:100]}) - using JS click")
            driver.execute_script('arguments[0].click();', element)
    path = _wait_for_pdf(download_dir, before, config.DOWNLOAD_TIMEOUT // 2)
    # a new tab may have been opened for the PDF - close it, return to the page
    try:
        for h in driver.window_handles:
            if h not in handles:
                driver.switch_to.window(h)
                driver.close()
        driver.switch_to.window(handles[0])
    except Exception:
        pass
    return path


def _download_via_navigation(driver, release, download_dir):
    before = set(os.listdir(download_dir))
    try:
        driver.get(release['url'])
    except Exception as exc:       # a download navigation can raise a timeout
        logger.debug(f"Navigation to PDF raised: {exc}")
    return _wait_for_pdf(download_dir, before, config.DOWNLOAD_TIMEOUT // 2)


def _pdf_url_inside(html, base_url):
    """A Results link that opened an HTML page (viewer / landing page): find
    the PDF it embeds or links to."""
    soup = BeautifulSoup(html, 'html.parser')
    found = []
    for tag, attr in (('iframe', 'src'), ('embed', 'src'), ('object', 'data'), ('a', 'href')):
        for el in soup.find_all(tag):
            url = el.get(attr) or ''
            if '.pdf' in url.lower():
                blob = (url + ' ' + _text(el) + ' ' + (el.get('title') or '')).lower()
                score = (2 if tag != 'a' else 0) + sum(1 for k in config.RESULTS_KEYWORDS if k in blob)
                found.append((score, urljoin(base_url, url)))
    m = re.search(r"""["'](?P<u>[^"']+\.pdf(?:\?[^"']*)?)["']""", html, re.I)
    if m:
        found.append((0, urljoin(base_url, m.group('u'))))
    found.sort(key=lambda f: -f[0])
    return found[0][1] if found else None


def _download_via_requests(release, download_dir, cookies=None, user_agent=None):
    headers = {
        'User-Agent': user_agent or config.USER_AGENT,
        'Accept': 'application/pdf,text/html;q=0.9,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9',
        'Referer': config.BASE_URL,
    }
    url = release['url']
    for hop in range(2):                      # hop 1 = PDF found inside an HTML page
        name = os.path.basename(urlparse(url).path)
        if not name.lower().endswith('.pdf'):
            name = f"{release['key']}-results.pdf"
        dest = os.path.join(download_dir, name)
        try:
            resp = requests.get(url, headers=headers, cookies=cookies or {},
                                stream=True, timeout=config.DOWNLOAD_TIMEOUT)
            resp.raise_for_status()
            with open(dest, 'wb') as fh:
                for chunk in resp.iter_content(65536):
                    if chunk:
                        fh.write(chunk)
        except Exception as exc:
            logger.warning(f"requests download failed: {exc}")
            return None
        if _is_pdf(dest):
            return dest
        try:
            with open(dest, 'rb') as fh:
                html = fh.read(2_000_000).decode('utf-8', 'ignore')
            os.remove(dest)
        except OSError:
            html = ''
        inner = _pdf_url_inside(html, url) if hop == 0 else None
        if not inner:
            logger.warning("requests download did not return a PDF")
            return None
        logger.info(f"Results link is a web page - PDF found inside it: {inner}")
        url = inner
    return None


def _safe(text):
    return ' '.join((text or '').split())[:60]


# ── Public entry point ────────────────────────────────────────────────────────

def _fetch_one(driver, release, run_dir, cookies, user_agent):
    """Download one release PDF (click -> navigation -> requests) and move it
    into its own month folder: <run_dir>/<YYYY-MM>/<original name>.pdf"""
    from selenium.common.exceptions import WebDriverException
    path = None
    if driver is not None:
        try:
            if _find_link_element(driver, release, visible_only=False) is None:
                logger.info("Link not in the current page - reloading the survey page")
                driver.get(config.BASE_URL)
                _wait_for_page(driver)
                _pause(config.PAGE_LOAD_WAIT)
            path = _download_via_click(driver, release, run_dir)
            if not path:
                logger.warning("Click did not produce a PDF - navigating to it directly")
                path = _download_via_navigation(driver, release, run_dir)
        except WebDriverException as exc:
            logger.warning(f"Browser error during download: {str(exc)[:150]}")
    if not path:
        logger.warning("Browser download failed - trying requests")
        path = _download_via_requests(release, run_dir, cookies, user_agent)
    if not path:
        raise RuntimeError(f"Could not download {release['url']}")

    base = re.sub(r'\s*\(\d+\)(?=\.pdf$)', '', os.path.basename(path), flags=re.I)
    month_dir = os.path.join(run_dir, release['key'])
    os.makedirs(month_dir, exist_ok=True)
    final = os.path.join(month_dir, base)
    if os.path.abspath(final) != os.path.abspath(path):
        if os.path.exists(final):
            os.remove(final)
        os.replace(path, final)
    return final


def download(run_dir=None, on_download=None):
    """Find the releases that still need processing and download their PDFs.

    Returns
    -------
    {'status':  'new' | 'no_new_data',
     'newest':  release dict of the newest release that has results,
     'items':   [{'release': {...}, 'pdf_path': str | None, 'error': str | None}],
                 oldest first; empty when status == 'no_new_data'
     'pending': ['December 2026', ...]}   rows whose results are not out yet

    on_download(item) is called right after each download (item also carries
    'index' and 'total'), so the caller can start processing the PDF while the
    next one is fetched.
    """
    if run_dir is None:
        run_dir = os.path.join(config.DOWNLOAD_DIR,
                               datetime.now().strftime(config.RUN_FOLDER_FORMAT))
    run_dir = os.path.abspath(run_dir)
    os.makedirs(run_dir, exist_ok=True)

    driver, html, cookies, user_agent = None, None, {}, None
    result = {'status': 'new', 'newest': None, 'items': [], 'pending': []}
    try:
        try:
            driver = _build_driver(run_dir)
            logger.info(f"Opening {config.BASE_URL}")
            driver.get(config.BASE_URL)
            _wait_for_page(driver)
            _pause(config.PAGE_LOAD_WAIT)
            logger.info(f"Loaded: '{_safe(driver.title)}' ({driver.current_url})")
            _human_scroll_page(driver)
            html = driver.page_source
            user_agent = driver.execute_script('return navigator.userAgent')
            cookies = {c['name']: c['value'] for c in driver.get_cookies()}
        except Exception as exc:
            logger.warning(f"Browser session failed ({exc}) - falling back to requests")
            _quit(driver)
            driver = None
            resp = requests.get(config.BASE_URL, timeout=config.WAIT_TIMEOUT,
                                headers={'User-Agent': config.USER_AGENT,
                                         'Accept-Language': 'en-US,en;q=0.9'})
            resp.raise_for_status()
            html = resp.text

        releases, pending = discover_releases(html)
        result['pending'] = pending
        if not releases:
            raise RuntimeError("No survey 'Results' links found on the page - "
                               "site structure changed beyond all fallbacks")
        result['newest'] = releases[0]
        logger.info(f"{len(releases)} release(s) with results; newest: "
                    f"{releases[0]['label']}; oldest: {releases[-1]['label']}")
        for p in pending:
            logger.info(f"Results not yet published for: {p}")

        todo = _select_releases(releases)
        if not todo:
            result['status'] = 'no_new_data'
            return result
        mode = ('target' if config.TARGET_RELEASE else
                'bulk' if config.BULK_MODE else 'latest')
        logger.info(f"{len(todo)} release(s) to download [{mode} mode]: "
                    f"{todo[0]['label']} .. {todo[-1]['label']}")

        for n, release in enumerate(todo, start=1):
            item = {'release': release, 'pdf_path': None, 'error': None,
                    'index': n, 'total': len(todo)}
            logger.info(f"[{n}/{len(todo)}] {release['label']} -> {release['url']}")
            try:
                item['pdf_path'] = _fetch_one(driver, release, run_dir, cookies, user_agent)
                logger.info(f"PDF saved: {item['pdf_path']} "
                            f"({os.path.getsize(item['pdf_path']):,} bytes)")
            except Exception as exc:
                item['error'] = f"download failed: {exc}"
                logger.error(f"{release['label']}: {item['error']}")
            result['items'].append(item)
            if on_download is not None:
                try:
                    on_download(item)
                except Exception as exc:
                    logger.error(f"{release['label']}: hand-off for processing failed: {exc}")
            if n < len(todo):
                _pause(config.BULK_DOWNLOAD_DELAY)
        return result
    finally:
        _quit(driver)
        time.sleep(0.5)                       # let Chrome release its file handles
        keep = [i['pdf_path'] for i in result['items'] if i['pdf_path']]
        _tidy_run_dir(run_dir, keep=keep or None)


def _wait_for_page(driver):
    from selenium.webdriver.support.ui import WebDriverWait
    try:
        WebDriverWait(driver, config.WAIT_TIMEOUT).until(
            lambda d: d.execute_script('return document.readyState') == 'complete'
            and d.execute_script(
                "return document.querySelectorAll('a[href*=\".pdf\"]').length") > 0)
    except Exception:
        logger.warning("Timed out waiting for PDF links - continuing with what loaded")


def _quit(driver):
    if driver is None:
        return
    try:
        driver.quit()
    except Exception:
        pass
