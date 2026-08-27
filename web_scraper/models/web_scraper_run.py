import ipaddress
import itertools
import json
import logging
import os
import re
import socket
import threading
import time
import traceback
from urllib import robotparser
from urllib.parse import urldefrag, urljoin, urlparse

import odoo
from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover - declared in external_dependencies
    requests = None
    BeautifulSoup = None

DEFAULT_USER_AGENT = 'Mozilla/5.0 (compatible; OdooWebScraper/1.0)'
REQUEST_TIMEOUT = 15
MAX_REDIRECTS = 5
DEFAULT_MAX_PAGE_BYTES = 10 * 1024 * 1024

ASSET_EXTENSIONS = {
    '.css', '.js', '.mjs', '.json', '.xml', '.rss',
    '.png', '.jpg', '.jpeg', '.gif', '.svg', '.ico', '.webp', '.bmp', '.tiff',
    '.woff', '.woff2', '.ttf', '.eot', '.otf',
    '.mp3', '.mp4', '.webm', '.avi', '.mov', '.wav',
    '.pdf', '.zip', '.rar', '.7z', '.gz', '.tar',
    '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
}

TEXT_CONTENT_TYPES = {'text/html', 'text/plain'}

DOM_TEXT_MIN_CHARS = 200          # below this, the DOM is treated as a JS-rendered shell
MIN_JSON_STRING_LEN = 20          # ignore short JSON leaves (ids, class names, slugs)
MAX_JSON_ISLAND_SCRIPT_BYTES = 5 * 1024 * 1024
MAX_JSON_ISLAND_LINKS = 300
JSON_LINK_PATH_RE = re.compile(r'^/[A-Za-z0-9][\w\-./~%]*$')


class ScraperBlockedHost(Exception):
    """Raised when a URL resolves to a network address the crawler refuses to fetch."""


# ── Concurrency control ─────────────────────────────────────────────────────
# Limits the number of crawl runs processed at the same time, mirroring the
# pattern used by button_action_queue. Configured via ir.config_parameter
# "web_scraper.max_concurrent_runs" (default 2).
_run_semaphores = {}
_semaphore_init_lock = threading.Lock()


def _get_run_semaphore(dbname):
    if dbname in _run_semaphores:
        return _run_semaphores[dbname]
    with _semaphore_init_lock:
        if dbname in _run_semaphores:
            return _run_semaphores[dbname]
        max_concurrent = 2
        try:
            reg = odoo.registry(dbname)
            with reg.cursor() as cr:
                env = api.Environment(cr, odoo.SUPERUSER_ID, {})
                max_concurrent = int(env['ir.config_parameter'].sudo().get_param(
                    'web_scraper.max_concurrent_runs', '2'
                ))
                max_concurrent = max(1, max_concurrent)
        except Exception:
            _logger.warning('Could not read web_scraper.max_concurrent_runs, defaulting to 2')
        _run_semaphores[dbname] = threading.Semaphore(max_concurrent)
        return _run_semaphores[dbname]


def _crawl_run_in_thread(dbname, run_id):
    sem = _get_run_semaphore(dbname)
    sem.acquire()
    try:
        reg = odoo.registry(dbname)
        with reg.cursor() as cr:
            env = api.Environment(cr, odoo.SUPERUSER_ID, {})
            run = env['web.scraper.run'].browse(run_id)
            if run.exists():
                run._process_run()
    except Exception:
        _logger.exception('Web scraper run %s crashed outside of _process_run', run_id)
    finally:
        sem.release()


class WebScraperRun(models.Model):
    _name = 'web.scraper.run'
    _description = 'Web Scraper Run'
    _order = 'id desc'

    name = fields.Char(compute='_compute_name', store=True)
    start_url = fields.Char(required=True)
    domain = fields.Char(compute='_compute_domain', store=True)
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('running', 'Running'),
            ('done', 'Done'),
            ('failed', 'Failed'),
            ('cancelled', 'Cancelled'),
        ],
        default='draft', required=True, index=True,
    )
    max_pages = fields.Integer(default=200, string='Max Pages')
    max_depth = fields.Integer(default=5, string='Max Depth', help='0 = unlimited')
    delay_ms = fields.Integer(default=500, string='Delay Between Requests (ms)')
    user_agent = fields.Char(default=DEFAULT_USER_AGENT)
    respect_robots_txt = fields.Boolean(default=True, string='Respect robots.txt')
    cancel_requested = fields.Boolean(default=False)

    started_at = fields.Datetime(readonly=True)
    finished_at = fields.Datetime(readonly=True)
    stop_reason = fields.Char(readonly=True)
    error = fields.Text(readonly=True)

    page_ids = fields.One2many('web.scraper.page', 'run_id', string='Pages')
    page_count = fields.Integer(compute='_compute_counts')
    pending_count = fields.Integer(compute='_compute_counts')
    fetched_count = fields.Integer(compute='_compute_counts')
    failed_count = fields.Integer(compute='_compute_counts')
    skipped_count = fields.Integer(compute='_compute_counts')
    progress = fields.Float(compute='_compute_counts')

    @api.depends('domain', 'started_at')
    def _compute_name(self):
        for run in self:
            stamp = fields.Datetime.to_string(run.started_at) if run.started_at else _('pending')
            run.name = '%s @ %s' % (run.domain or '?', stamp)

    @api.depends('start_url')
    def _compute_domain(self):
        for run in self:
            parsed = urlparse(run.start_url or '')
            run.domain = self._normalize_netloc(parsed.netloc)

    def _compute_counts(self):
        counts_by_run = {}
        if self.ids:
            groups = self.env['web.scraper.page']._read_group(
                [('run_id', 'in', self.ids)],
                groupby=['run_id', 'state'],
                aggregates=['__count'],
            )
            for run, state, count in groups:
                counts_by_run.setdefault(run.id, {})[state] = count
        for run in self:
            c = counts_by_run.get(run.id, {})
            run.pending_count = c.get('pending', 0)
            run.fetched_count = c.get('fetched', 0)
            run.failed_count = c.get('failed', 0)
            run.skipped_count = c.get('skipped', 0)
            run.page_count = sum(c.values())
            done = run.fetched_count + run.failed_count + run.skipped_count
            run.progress = (done / run.page_count * 100.0) if run.page_count else 0.0

    # ── URL / domain helpers ─────────────────────────────────────────────────
    @api.model
    def _normalize_netloc(self, netloc):
        netloc = (netloc or '').lower()
        if netloc.startswith('www.'):
            netloc = netloc[4:]
        return netloc

    @api.model
    def _normalize_url(self, url, base=None):
        if base:
            url = urljoin(base, url)
        url, _fragment = urldefrag(url)
        return url

    def _same_domain(self, netloc):
        self.ensure_one()
        return self._normalize_netloc(netloc) == self.domain

    def _unsafe_host_reason(self, hostname):
        """Returns a reason string if *hostname* must not be fetched, else None.

        Resolves the hostname and rejects private/loopback/link-local/reserved
        addresses to defend against SSRF: this feature has the server fetch an
        arbitrary, admin-supplied URL, so without this guard a run could be
        pointed at internal services (e.g. http://127.0.0.1/...).
        """
        if self.env['ir.config_parameter'].sudo().get_param('web_scraper.allow_private_networks'):
            return None
        if not hostname:
            return 'no hostname in URL'
        try:
            infos = socket.getaddrinfo(hostname, None)
        except socket.gaierror as e:
            return 'DNS resolution failed: %s' % e
        for info in infos:
            addr = info[4][0]
            try:
                ip = ipaddress.ip_address(addr)
            except ValueError:
                continue
            if (ip.is_private or ip.is_loopback or ip.is_link_local
                    or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
                return 'blocked: private/loopback network address (%s)' % addr
        return None

    def _safe_get(self, url):
        """requests.get() with a manual, SSRF-checked redirect loop.

        Each hop's host is checked with :meth:`_unsafe_host_reason` before the
        request is made, so a redirect cannot be used to reach a blocked
        network address that the initial URL didn't point to.
        """
        headers = {'User-Agent': self.user_agent or DEFAULT_USER_AGENT}
        for _hop in range(MAX_REDIRECTS + 1):
            parsed = urlparse(url)
            if parsed.scheme not in ('http', 'https'):
                raise ValueError('unsupported URL scheme: %s' % parsed.scheme)
            reason = self._unsafe_host_reason(parsed.hostname)
            if reason:
                raise ScraperBlockedHost(reason)
            resp = requests.get(
                url, headers=headers, timeout=REQUEST_TIMEOUT,
                stream=True, allow_redirects=False,
            )
            if resp.is_redirect or resp.is_permanent_redirect:
                location = resp.headers.get('Location')
                resp.close()
                if not location:
                    raise ValueError('redirect response without Location header')
                url = urljoin(url, location)
                continue
            return resp, url
        raise ValueError('too many redirects')

    # ── Actions ──────────────────────────────────────────────────────────────
    def action_start(self):
        self.ensure_one()
        if requests is None or BeautifulSoup is None:
            raise UserError(_("The 'requests', 'bs4' and 'lxml' Python packages are required."))
        if self.state not in ('draft', 'failed', 'cancelled'):
            raise UserError(_("This run cannot be started from its current state."))
        parsed = urlparse(self.start_url or '')
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            raise UserError(_("Start URL must be a valid absolute http(s) URL."))
        reason = self._unsafe_host_reason(parsed.hostname)
        if reason:
            raise UserError(_("Cannot start this run: %s", reason))

        self.page_ids.unlink()
        self.env['web.scraper.page'].create({
            'run_id': self.id,
            'url': self._normalize_url(self.start_url),
            'depth': 0,
            'state': 'pending',
        })
        self.write({
            'state': 'running',
            'started_at': fields.Datetime.now(),
            'finished_at': False,
            'stop_reason': False,
            'error': False,
            'cancel_requested': False,
        })
        self.env.cr.commit()
        self._dispatch_thread(self.id)

    def action_cancel(self):
        for run in self:
            if run.state == 'running':
                run.write({'cancel_requested': True})

    @api.model
    def _cron_fail_stale_runs(self):
        """A background thread dies silently if its worker is recycled or the
        instance is redeployed mid-crawl, leaving the run stuck in 'running'
        forever with no way to retry it. Detect and fail those runs.
        """
        stale_before = fields.Datetime.subtract(fields.Datetime.now(), minutes=15)
        running = self.search([('state', '=', 'running')])
        for run in running:
            timestamps = [d for d in run.page_ids.mapped('fetched_at') if d]
            if run.started_at:
                timestamps.append(run.started_at)
            last_activity = max(timestamps, default=False)
            if last_activity and last_activity < stale_before:
                run.write({
                    'state': 'failed',
                    'error': 'Interrupted: worker restarted before the run finished',
                    'finished_at': fields.Datetime.now(),
                    'stop_reason': 'error',
                })

    @api.model
    def _dispatch_thread(self, run_id):
        thread = threading.Thread(
            target=_crawl_run_in_thread,
            args=(self.env.cr.dbname, run_id),
            name='web_scraper_run_%s' % run_id,
            daemon=True,
        )
        thread.start()

    # ── Crawl ────────────────────────────────────────────────────────────────
    def _process_run(self):
        self.ensure_one()
        try:
            self._crawl()
        except Exception:
            err = traceback.format_exc()
            _logger.error('Web scraper run %s failed:\n%s', self.id, err)
            self.env.cr.rollback()
            self.write({
                'state': 'failed',
                'error': err,
                'finished_at': fields.Datetime.now(),
                'stop_reason': 'error',
            })
            self.env.cr.commit()

    def _build_robots_parser(self):
        if not self.respect_robots_txt:
            return None
        try:
            robots_url = urljoin(self.start_url, '/robots.txt')
            resp, _final_url = self._safe_get(robots_url)
            try:
                if resp.status_code != 200:
                    return None
                content = resp.content[:1_000_000].decode('utf-8', errors='replace')
            finally:
                resp.close()
            rp = robotparser.RobotFileParser()
            rp.parse(content.splitlines())
            return rp
        except Exception:
            _logger.info('Could not fetch/parse robots.txt for run %s, defaulting to allow-all', self.id, exc_info=True)
            return None

    def _extract_json_island(self, soup, base_url):
        """Recover text/links from a JSON data island (e.g. Next.js __NEXT_DATA__).

        Some sites ship their real content and navigation as JSON inside a
        <script type="application/json"> tag, meant to be rendered client-side
        by JavaScript. This module does not execute JavaScript, so on such
        pages the DOM itself is a near-empty shell. Walking that JSON recovers
        both the page text and same-domain links without a headless browser.
        """
        self.ensure_one()
        texts = []
        links = set()

        def walk(node, depth):
            if depth > 25 or len(links) >= MAX_JSON_ISLAND_LINKS:
                return
            if isinstance(node, dict):
                for value in node.values():
                    walk(value, depth + 1)
            elif isinstance(node, list):
                for item in node:
                    walk(item, depth + 1)
            elif isinstance(node, str):
                if ' ' in node and len(node) >= MIN_JSON_STRING_LEN:
                    texts.append(node)
                if len(links) < MAX_JSON_ISLAND_LINKS:
                    candidate = None
                    if JSON_LINK_PATH_RE.match(node):
                        candidate = urljoin(base_url, node)
                    elif node.startswith('http://') or node.startswith('https://'):
                        candidate = node
                    if candidate:
                        link = self._normalize_url(candidate)
                        link_parsed = urlparse(link)
                        if link_parsed.scheme in ('http', 'https') and self._same_domain(link_parsed.netloc):
                            links.add(link)

        for script in soup.find_all('script', attrs={'type': 'application/json'}):
            raw = script.string
            if not raw or len(raw.encode('utf-8', errors='ignore')) > MAX_JSON_ISLAND_SCRIPT_BYTES:
                continue
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            walk(data, 0)

        return ' '.join(texts), links

    def _crawl(self):
        Page = self.env['web.scraper.page']
        max_page_bytes = int(self.env['ir.config_parameter'].sudo().get_param(
            'web_scraper.max_page_bytes', DEFAULT_MAX_PAGE_BYTES
        ))
        robots_parser = self._build_robots_parser()
        known_urls = set(Page.search([('run_id', '=', self.id)]).mapped('url'))
        max_pages_hit = False

        while True:
            self.env.cr.commit()
            self.invalidate_recordset(['cancel_requested'])
            if self.cancel_requested:
                stop_reason = 'cancelled'
                break

            page = Page.search([('run_id', '=', self.id), ('state', '=', 'pending')], order='id asc', limit=1)
            if not page:
                stop_reason = 'max_pages_reached' if max_pages_hit else 'completed'
                break

            if self.max_pages and len(known_urls) >= self.max_pages:
                max_pages_hit = True

            max_pages_hit = self._fetch_page(page, robots_parser, known_urls, max_page_bytes, max_pages_hit)
            self.env.cr.commit()

            if self.delay_ms:
                time.sleep(self.delay_ms / 1000.0)

        final_state = 'cancelled' if stop_reason == 'cancelled' else 'done'
        self.write({
            'state': final_state,
            'finished_at': fields.Datetime.now(),
            'stop_reason': stop_reason,
        })
        self.env.cr.commit()

    def _fetch_page(self, page, robots_parser, known_urls, max_page_bytes, max_pages_hit):
        url = page.url
        parsed = urlparse(url)

        ext = os.path.splitext(parsed.path)[1].lower()
        if ext in ASSET_EXTENSIONS:
            page.write({'state': 'skipped', 'skip_reason': 'asset extension'})
            return max_pages_hit

        if robots_parser is not None and not robots_parser.can_fetch(self.user_agent or DEFAULT_USER_AGENT, url):
            page.write({'state': 'skipped', 'skip_reason': 'robots.txt disallowed'})
            return max_pages_hit

        try:
            resp, final_url = self._safe_get(url)
        except ScraperBlockedHost as e:
            page.write({'state': 'failed', 'error_message': str(e)[:255]})
            return max_pages_hit
        except Exception as e:
            page.write({'state': 'failed', 'error_message': ('%s: %s' % (type(e).__name__, e))[:255]})
            return max_pages_hit

        try:
            http_status = resp.status_code
            content_type_header = resp.headers.get('Content-Type', '')
            content_type = content_type_header.split(';')[0].strip().lower()

            if content_type not in TEXT_CONTENT_TYPES:
                page.write({
                    'state': 'skipped',
                    'http_status': http_status,
                    'content_type': content_type_header,
                    'skip_reason': 'non-text content-type: %s' % (content_type or 'unknown'),
                })
                return max_pages_hit

            body = bytearray()
            try:
                for chunk in resp.iter_content(chunk_size=65536):
                    body.extend(chunk)
                    if len(body) > max_page_bytes:
                        raise ValueError('response exceeded max size (%d bytes)' % max_page_bytes)
            except ValueError:
                page.write({
                    'state': 'failed',
                    'http_status': http_status,
                    'content_type': content_type_header,
                    'error_message': 'response exceeded max size',
                })
                return max_pages_hit
        finally:
            resp.close()

        attachment = self.env['ir.attachment'].create({
            'name': (parsed.path.rsplit('/', 1)[-1] or 'index') + ('.html' if content_type == 'text/html' else '.txt'),
            'raw': bytes(body),
            'res_model': 'web.scraper.page',
            'res_id': page.id,
            'mimetype': content_type_header or content_type,
        })

        vals = {
            'state': 'fetched',
            'http_status': http_status,
            'content_type': content_type_header,
            'attachment_id': attachment.id,
            'fetched_at': fields.Datetime.now(),
        }

        if content_type == 'text/html':
            soup = BeautifulSoup(bytes(body), 'lxml')
            vals['title'] = soup.title.get_text(strip=True) if soup.title else False

            dom_text = soup.get_text(separator=' ', strip=True)
            json_text, json_links = ('', set())
            if len(dom_text) < DOM_TEXT_MIN_CHARS:
                json_text, json_links = self._extract_json_island(soup, final_url)

            vals['text_content'] = (dom_text + '\n\n' + json_text).strip() if json_text else dom_text
            vals['extraction_method'] = 'json_island' if json_text else 'dom'

            if not (self.max_depth and page.depth + 1 > self.max_depth):
                dom_links = (self._normalize_url(a['href'], base=final_url) for a in soup.find_all('a', href=True))
                for link in itertools.chain(dom_links, json_links):
                    if self.max_pages and len(known_urls) >= self.max_pages:
                        max_pages_hit = True
                        break
                    link_parsed = urlparse(link)
                    if link_parsed.scheme not in ('http', 'https'):
                        continue
                    if not self._same_domain(link_parsed.netloc):
                        continue
                    if link in known_urls:
                        continue
                    known_urls.add(link)
                    self.env['web.scraper.page'].create({
                        'run_id': self.id,
                        'url': link,
                        'depth': page.depth + 1,
                        'parent_url': final_url,
                        'state': 'pending',
                    })

        page.write(vals)
        return max_pages_hit
