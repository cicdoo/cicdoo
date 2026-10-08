import logging
import time

import requests

from odoo import api, fields, models, modules
from odoo.exceptions import UserError

from .odoo_partner_scrap import BASE_URL, parse_list

_logger = logging.getLogger(__name__)

USER_AGENT = 'CICDoo-PartnerDirectoryBot/1.0 (+https://cicdoo.com; polite, rate-limited)'
LIST_PAGES_PER_TICK = 5
DETAILS_PER_TICK = 30
DEFAULT_ENTRY = 'https://www.odoo.com/partners?country_all=1'


class OdooPartnerScrapJob(models.Model):
    _name = 'odoo.partner.scrap.job'
    _description = 'Odoo Partner Scrape Run'
    _order = 'id desc'

    name = fields.Char(compute='_compute_name')
    state = fields.Selection([('draft', 'Draft'), ('running', 'Running'), ('done', 'Done'),
                              ('failed', 'Failed')], default='draft', required=True)
    entry_url = fields.Char()
    max_pages = fields.Integer(help='0 = use the global setting.')
    next_page = fields.Integer(default=1)
    total_pages = fields.Integer()
    list_done = fields.Boolean()
    pending_urls = fields.Json(default=list)
    pending_count = fields.Integer(compute='_compute_pending_count')
    created_count = fields.Integer()
    updated_count = fields.Integer()
    failed_count = fields.Integer()
    log = fields.Text()
    started_at = fields.Datetime()
    finished_at = fields.Datetime()

    @api.depends('create_date')
    def _compute_name(self):
        for job in self:
            job.name = 'Scrape run #%s' % (job.id or 'new')

    @api.depends('pending_urls')
    def _compute_pending_count(self):
        for job in self:
            job.pending_count = len(job.pending_urls or [])

    # -- helpers -------------------------------------------------------
    def _commit(self):
        if not modules.module.current_test:
            self.env.cr.commit()

    @api.model
    def _get_param(self, key, default):
        return self.env['ir.config_parameter'].sudo().get_param('odoo_partner_scraper.' + key) or default

    @api.model
    def _http_get(self, url):
        """GET ``url`` with retries on 429/5xx; returns the HTML text."""
        last = None
        for attempt in range(3):
            try:
                resp = requests.get(url, timeout=20, headers={'User-Agent': USER_AGENT, 'Accept': 'text/html,*/*'})
                if resp.status_code == 429 or resp.status_code >= 500:
                    last = 'HTTP %s' % resp.status_code
                    time.sleep(2 ** (attempt + 1))
                    continue
                resp.raise_for_status()
                return resp.text
            except requests.RequestException as e:
                last = str(e)
                time.sleep(2 ** attempt)
        raise UserError(self.env._("Request failed for %(url)s: %(error)s", url=url, error=last))

    def _list_url(self, page):
        entry = self.entry_url or self._get_param('entry_url', DEFAULT_ENTRY)
        base = entry.split('?')[0].rstrip('/')
        if page <= 1:
            return base + '?country_all=True'
        return '%s/page/%d?country_all=True' % (base, page)

    def _append_log(self, message):
        self.log = ((self.log or '') + message + '\n')[-20000:]

    # -- actions -------------------------------------------------------
    @api.model
    def action_start(self):
        job = self.create({'state': 'running', 'next_page': 1, 'started_at': fields.Datetime.now(),
                           'entry_url': self._get_param('entry_url', DEFAULT_ENTRY)})
        self._trigger_cron()
        return job

    def action_scrape_now(self):
        job = self.action_start()
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': job.id,
                'view_mode': 'form'}

    def action_resume(self):
        self.filtered(lambda j: j.state == 'failed').state = 'running'
        self._trigger_cron()

    def action_cancel(self):
        self.filtered(lambda j: j.state in ('draft', 'running')).write(
            {'state': 'failed', 'finished_at': fields.Datetime.now()})

    @api.model
    def _trigger_cron(self):
        cron = self.env.ref('odoo_partner_scraper.ir_cron_process_queue', raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger()

    # -- worker --------------------------------------------------------
    @api.model
    def _cron_process_queue(self):
        job = self.search([('state', '=', 'running')], order='id', limit=1)
        if not job:
            return
        try:
            job._process_tick()
        except Exception as e:  # noqa: BLE001 - keep the queue alive, record the reason
            self.env.cr.rollback()
            _logger.exception("Partner scraper run %s failed", job.id)
            job = self.browse(job.id)
            job.write({'state': 'failed', 'finished_at': fields.Datetime.now()})
            job._append_log('FATAL: %s' % e)
            self._commit()
            return
        if job.state == 'running':
            self._trigger_cron()

    def _process_tick(self):
        self.ensure_one()
        delay = float(self._get_param('delay', 1.0))
        max_pages = self.max_pages or int(self._get_param('max_pages', 250))
        urls = list(self.pending_urls or [])
        # 1. list pages
        for _i in range(LIST_PAGES_PER_TICK):
            if self.list_done:
                break
            try:
                html = self._http_get(self._list_url(self.next_page))
            except UserError as e:
                self._append_log('List page %s: %s' % (self.next_page, e))
                self.failed_count += 1
                self.next_page += 1
                if self.next_page > max_pages:
                    self.list_done = True
                self._commit()
                continue
            found, total = parse_list(html)
            if total:
                self.total_pages = min(total, max_pages)
            new = [u for u in found if u not in urls]
            if not found or (self.next_page > 1 and not new):
                self.list_done = True
            else:
                urls.extend(new)
                self.next_page += 1
                if self.next_page > max_pages or (self.total_pages and self.next_page > self.total_pages):
                    self.list_done = True
            self.pending_urls = urls
            self._commit()
            time.sleep(delay)
        # 2. detail pages
        Scrap = self.env['odoo.partner.scrap']
        batch, urls = urls[:DETAILS_PER_TICK], urls[DETAILS_PER_TICK:]
        for url in batch:
            try:
                html = self._http_get(BASE_URL + url)
                with self.env.cr.savepoint():
                    _rec, created = Scrap._upsert_from_html(url, html)
                if created:
                    self.created_count += 1
                else:
                    self.updated_count += 1
            except Exception as e:  # noqa: BLE001 - one bad page must not stop the run
                self.failed_count += 1
                self._append_log('%s: %s' % (url, e))
            time.sleep(delay)
        self.pending_urls = urls
        if self.list_done and not urls:
            self.write({'state': 'done', 'finished_at': fields.Datetime.now()})
        self._commit()
