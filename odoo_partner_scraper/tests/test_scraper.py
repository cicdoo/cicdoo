import os
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.odoo_partner_scraper.models.odoo_partner_scrap import parse_detail, parse_list

FIXTURES = os.path.join(os.path.dirname(__file__), 'fixtures')
DETAIL_URL = '/partners/advicts-4302382'


def _read(name):
    with open(os.path.join(FIXTURES, name), encoding='utf-8') as f:
        return f.read()


@tagged('post_install', '-at_install')
class TestPartnerScraper(TransactionCase):

    def test_parse_list(self):
        urls, total = parse_list(_read('list.html'))
        self.assertEqual(len(urls), 5)
        self.assertEqual(total, 222)
        self.assertNotIn('/partners/country/1', urls)

    def test_parse_detail(self):
        vals = parse_detail(_read('detail.html'))
        self.assertEqual(vals['name'], 'Advicts')
        self.assertEqual(vals['grade'], 'gold')
        self.assertEqual(vals['country_name'], 'Iraq')
        self.assertEqual(vals['zip'], '44001')
        self.assertEqual(vals['email'], 'odoo@advicts.com')
        self.assertEqual(vals['avg_users'], 34)

    def test_upsert_and_categorization(self):
        Scrap = self.env['odoo.partner.scrap']
        rec, created = Scrap._upsert_from_html(DETAIL_URL, _read('detail.html'))
        self.assertTrue(created)
        self.assertEqual(rec.country_id.code, 'IQ')
        self.assertEqual(rec.size, 'small')
        self.assertIn('Wholesale / Retail', rec.industry_ids.mapped('name'))
        self.assertNotIn('Real Estate', rec.industry_ids.mapped('name'))
        self.assertIn('Training', rec.service_ids.mapped('name'))
        rec2, created = Scrap._upsert_from_html(DETAIL_URL, _read('detail.html'))
        self.assertFalse(created)
        self.assertEqual(rec, rec2)
        self.assertEqual(Scrap.search_count([('odoo_partner_id', '=', 4302382)]), 1)

    def test_convert_to_lead_idempotent(self):
        rec, _c = self.env['odoo.partner.scrap']._upsert_from_html(DETAIL_URL, _read('detail.html'))
        lead = rec.action_convert_to_lead()
        self.assertEqual(rec.state, 'converted')
        self.assertEqual(lead.email_from, 'odoo@advicts.com')
        self.assertIn('Odoo Gold Partner', lead.tag_ids.mapped('name'))
        again = rec.action_convert_to_lead()
        self.assertEqual(lead, again)
        self.assertEqual(self.env['crm.lead'].search_count([('partner_name', '=', 'Advicts')]), 1)

    def test_job_queue(self):
        Job = self.env['odoo.partner.scrap.job']
        self.env['ir.config_parameter'].set_param('odoo_partner_scraper.delay', '0')
        job = Job.create({'state': 'running', 'max_pages': 1})

        def fake_get(_self, url):
            return _read('detail.html') if '-4302382' in url else _read('list.html').replace(
                'advicts-4302382', 'advicts-4302382')

        with patch.object(type(Job), '_http_get', fake_get):
            job._process_tick()
        self.assertTrue(job.list_done)
        # 5 listed urls: advicts parses fine, the others get the same page (same id
        # slug mismatch is irrelevant) -> counted as created/updated/failed, never aborting
        self.assertEqual(job.state, 'done')
        self.assertEqual(job.created_count + job.updated_count + job.failed_count, 5)
        self.assertTrue(job.created_count >= 1)
