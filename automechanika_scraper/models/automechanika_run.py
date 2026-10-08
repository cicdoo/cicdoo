import html
import json
import logging
import re
import time
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

DEFAULT_ENTRY_URL = (
    "https://automechanika-dubai.ae.messefrankfurt.com/dubai/en/exhibitor-list.html"
    "?page=1&pagesize=30&categoryId=mf_ppx_slx_9848305&country=ARE"
)
SEARCH_API_URL = (
    "https://api.messefrankfurt.com/service/esb_api"
    "/exhibitor-service/api/2.1/public/exhibitor/search"
)
USER_AGENT = "Mozilla/5.0 (compatible; OdooAutomechanikaScraper/1.0)"
TIMEOUT = 30
RETRIES = 3
DELAY = 1.0
# Seconds a cron tick may spend on one run before re-queueing it (limit_time_real_cron is 1800).
TIME_BUDGET = 1200


class AutomechanikaScraperRun(models.Model):
    _name = 'automechanika.scraper.run'
    _description = "Automechanika Scraper Run"
    _order = 'id desc'

    name = fields.Char(required=True, default="Automechanika run")
    entry_url = fields.Char(required=True, default=DEFAULT_ENTRY_URL)
    api_key = fields.Char(help="Optional override. When empty the public key is read from the site's main.js.")
    state = fields.Selection(
        [('draft', "Draft"), ('queued', "Queued"), ('running', "Running"), ('done', "Done"), ('failed', "Failed")],
        default='draft', required=True, readonly=True)
    page_size = fields.Integer(default=30)
    max_pages = fields.Integer(help="Limit the number of list pages fetched (0 = all).")
    total_hits = fields.Integer(readonly=True)
    scraped_count = fields.Integer(readonly=True)
    failed_count = fields.Integer(readonly=True)
    next_page = fields.Integer(readonly=True, copy=False, help="Page to resume from (0 = start from the entry URL page).")
    last_activity = fields.Datetime(readonly=True, copy=False)
    log = fields.Text(readonly=True)
    exhibitor_ids = fields.One2many('automechanika.exhibitor', 'run_id', string="Exhibitors")
    exhibitor_count = fields.Integer(compute='_compute_exhibitor_count')

    @api.depends('exhibitor_ids')
    def _compute_exhibitor_count(self):
        data = {r.id: n for r, n in self.env['automechanika.exhibitor']._read_group(
            [('run_id', 'in', self.ids)], ['run_id'], ['__count'])}
        for run in self:
            run.exhibitor_count = data.get(run.id, 0)

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------
    def _get(self, session, url, **kwargs):
        last = None
        for attempt in range(RETRIES):
            try:
                resp = session.get(url, timeout=TIMEOUT, **kwargs)
                if resp.status_code == 429 or resp.status_code >= 500:
                    last = requests.HTTPError("HTTP %s for %s" % (resp.status_code, url))
                    time.sleep(DELAY * (attempt + 1))
                    continue
                resp.raise_for_status()
                return resp
            except requests.HTTPError:
                raise
            except requests.RequestException as e:
                last = e
                time.sleep(DELAY * (attempt + 1))
        raise last

    def _session(self):
        session = requests.Session()
        session.headers['User-Agent'] = USER_AGENT
        return session

    # ------------------------------------------------------------------
    # Parsers (isolated: the third-party site may change)
    # ------------------------------------------------------------------
    def _parse_entry_url(self):
        self.ensure_one()
        qs = parse_qs(urlparse(self.entry_url).query)

        def first(key, default=''):
            return (qs.get(key) or [default])[0]

        return {
            'page': int(first('page', '1') or 1),
            'pagesize': int(first('pagesize', '') or self.page_size or 30),
            'categoryId': first('categoryId'),
            'country': first('country'),
        }

    def _load_page_config(self, session):
        """Return (event_id, main_js_url) read from the entry page."""
        resp = self._get(session, self.entry_url)
        text = html.unescape(resp.text)
        m = re.search(r'"API_EVENT_ID"\s*:\s*"([^"]+)"', text)
        if not m:
            raise UserError("API_EVENT_ID not found in the entry page.")
        js = re.search(r'src="([^"]*exhibitorsearch[^"]*/main\.js[^"]*)"', text)
        js_url = urljoin(self.entry_url, js.group(1)) if js else \
            "https://exhibitorsearch.messefrankfurt.com/assets/main.js"
        return m.group(1), js_url

    def _get_api_key(self, session, js_url):
        if self.api_key:
            return self.api_key
        js = self._get(session, js_url).text
        m = re.search(r'APIKEY_PUBLIC_PRD"\s*,\s*\{[^}]*?value\s*:\s*"([^"]+)"', js)
        if not m:
            raise UserError("Could not extract the API key from %s; set one on the run." % js_url)
        return m.group(1)

    def _fetch_list_page(self, session, api_key, event_id, filters, page):
        params = {
            'language': 'en-GB', 'q': '', 'orderBy': 'name',
            'pageNumber': page, 'pageSize': filters['pagesize'],
            'findEventVariable': event_id,
        }
        for key in ('country', 'categoryId'):
            if filters[key]:
                params[key] = filters[key]
        resp = self._get(session, SEARCH_API_URL, params=params, headers={'apikey': api_key})
        try:
            data = resp.json()
        except ValueError:
            raise UserError("Search API returned a non-JSON answer.")
        if not data.get('success'):
            raise UserError("Search API error: %s" % (data.get('message') or data.get('systemErrors')))
        result = data['result']
        return result.get('hits') or [], (result.get('metaData') or {}).get('hitsTotal', 0)

    def _detail_url(self, rewrite_id):
        base = self.entry_url.split('exhibitor-list.html')[0]
        return "%sexhibitor-list.detail.html/%s.html" % (base, rewrite_id)

    def _fetch_detail(self, session, rewrite_id):
        resp = self._get(session, self._detail_url(rewrite_id))
        soup = BeautifulSoup(resp.text, 'lxml')
        profile = {}
        for tag in soup.find_all('script', type='application/ld+json'):
            try:
                data = json.loads(tag.string or '')
            except ValueError:
                continue
            if isinstance(data, dict) and data.get('@type') == 'ProfilePage':
                profile = data
                break
        if not profile:
            # Some exhibitors have no published profile page: the search API data is all there is.
            return {}
        author = profile.get('author') or {}
        address = author.get('address') or {}
        return {
            'name': author.get('name'),
            'website': author.get('url'),
            'phone': author.get('telephone'),
            'email': author.get('email'),
            'street': address.get('streetAddress'),
            'city': address.get('addressLocality'),
            'country_code': address.get('addressCountry'),
            'source_modified': profile.get('dateModified'),
        }

    def _hit_values(self, hit):
        ex = hit.get('exhibitor') or {}
        addr = ex.get('address') or {}
        halls = (ex.get('exhibition') or {}).get('exhibitionHall') or []
        hall = halls[0] if halls else {}
        stands = hall.get('stand') or []
        cats = []
        for cat in ex.get('categories') or []:
            cats.append(cat.get('name'))
            cats.extend(s.get('name') for s in cat.get('subCategories') or [])
        vals = {
            'name': ex.get('name'),
            'website': ex.get('homepage'),
            'email': addr.get('email'),
            'phone': addr.get('tel'),
            'street': addr.get('street'),
            'city': addr.get('city'),
            'country_code': (addr.get('country') or {}).get('iso3'),
            'hall': hall.get('name'),
            'stand': stands[0].get('name') if stands else False,
            'description': (ex.get('description') or {}).get('text'),
            'categories': "\n".join(c for c in cats if c),
        }
        return {k: v for k, v in vals.items() if v}

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _fail(self, message):
        self.env.cr.rollback()
        self.env.invalidate_all()
        self.write({'state': 'failed', 'log': message})
        self.env.cr.commit()
        _logger.warning("Automechanika run %s failed: %s", self.id, message)

    def action_run(self):
        runs = self.filtered(lambda r: r.state in ('draft', 'failed', 'done'))
        if runs:
            runs.write({'state': 'queued', 'log': False, 'total_hits': 0, 'scraped_count': 0,
                        'failed_count': 0, 'next_page': 0, 'last_activity': False})
            self.env.ref('automechanika_scraper.ir_cron_automechanika_scraper_run')._trigger()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': "Automechanika Scraper",
                'message': "Scrape queued, running in background",
                'type': 'success',
                'sticky': False,
            },
        }

    def _run_one(self):
        """Cron-side worker: resumable, commits after every page."""
        self.ensure_one()
        started = time.monotonic()
        self.write({'state': 'running', 'log': False})
        self.env.cr.commit()
        Exhibitor = self.env['automechanika.exhibitor']
        try:
            session = self._session()
            filters = self._parse_entry_url()
            event_id, js_url = self._load_page_config(session)
            api_key = self._get_api_key(session, js_url)
            first_page = filters['page']
            page = self.next_page or first_page
            scraped, failed, total = self.scraped_count, self.failed_count, self.total_hits
            while True:
                hits, total = self._fetch_list_page(session, api_key, event_id, filters, page)
                if not hits:
                    break
                for hit in hits:
                    vals = self._hit_values(hit)
                    rid = (hit.get('exhibitor') or {}).get('rewriteId')
                    if not rid or not vals.get('name'):
                        continue
                    vals.update(rewrite_id=rid, run_id=self.id, detail_url=self._detail_url(rid))
                    try:
                        time.sleep(DELAY)
                        detail = self._fetch_detail(session, rid)
                        vals.update({k: v for k, v in detail.items() if v})
                        vals.update(scrape_state='done', error=False)
                        scraped += 1
                    except Exception as e:
                        vals.update(scrape_state='failed', error=str(e))
                        failed += 1
                    existing = Exhibitor.search([('run_id', '=', self.id), ('rewrite_id', '=', rid)])
                    if existing:
                        existing.write(vals)
                    else:
                        Exhibitor.create(vals)
                self.write({'total_hits': total, 'scraped_count': scraped, 'failed_count': failed,
                            'next_page': page + 1, 'last_activity': fields.Datetime.now()})
                self.env.cr.commit()
                if page * filters['pagesize'] >= total:
                    break
                if self.max_pages and page - first_page + 1 >= self.max_pages:
                    break
                page += 1
                if time.monotonic() - started > TIME_BUDGET:
                    self.write({'state': 'queued'})
                    self.env.cr.commit()
                    self.env.ref('automechanika_scraper.ir_cron_automechanika_scraper_run')._trigger()
                    return
                time.sleep(DELAY)
            self.write({'state': 'done', 'total_hits': total,
                        'log': "Scraped %s exhibitors, %s failed (of %s hits)." % (scraped, failed, total)})
            self.env.cr.commit()
        except Exception as e:
            self._fail("%s: %s" % (type(e).__name__, e))

    @api.model
    def action_run_cron(self):
        # The cron is single-flight: a run still 'running' here belongs to a crashed worker.
        stale = self.search([('state', '=', 'running')])
        if stale:
            stale.write({'state': 'queued'})
            self.env.cr.commit()
        for run_id in self.search([('state', '=', 'queued')], order='id').ids:
            self.env.cr.execute(
                "SELECT id FROM automechanika_scraper_run WHERE id = %s AND state = 'queued' "
                "FOR UPDATE SKIP LOCKED", [run_id])
            if not self.env.cr.fetchone():
                continue
            self.env.invalidate_all()
            self.browse(run_id)._run_one()

    def action_view_exhibitors(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': "Exhibitors",
            'res_model': 'automechanika.exhibitor',
            'view_mode': 'list,form',
            'domain': [('run_id', '=', self.id)],
        }

    def action_reset(self):
        self.write({'state': 'draft', 'next_page': 0, 'log': False})
