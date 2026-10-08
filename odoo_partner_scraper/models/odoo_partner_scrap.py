import hashlib
import logging
import re

from bs4 import BeautifulSoup

from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

BASE_URL = 'https://www.odoo.com'
GRADES = [('gold', 'Gold'), ('silver', 'Silver'), ('ready', 'Ready'),
          ('learning', 'Learning'), ('other', 'Other')]
SIZES = [('micro', 'Micro (< 10 users)'), ('small', 'Small (10-49 users)'),
         ('medium', 'Medium (50-249 users)'), ('large', 'Large (250+ users)')]


def _clean(text):
    return re.sub(r'\s+', ' ', (text or '').replace('\xa0', ' ')).strip()


def parse_list(html):
    """Return (detail urls in page order, total number of list pages or 0)."""
    soup = BeautifulSoup(html, 'lxml')
    urls = []
    for a in soup.select('a[href^="/partners/"]'):
        href = a['href'].split('?')[0].split('#')[0]
        if re.fullmatch(r'/partners/[^/]+-\d+', href) and href not in urls:
            urls.append(href)
    pages = [int(a.get_text(strip=True)) for a in soup.select('.pagination a')
             if a.get_text(strip=True).isdigit()]
    return urls, max(pages or [0])


def parse_detail(html):
    """Pure function: extract partner values from a detail page (no ORM)."""
    soup = BeautifulSoup(html, 'lxml')

    def prop(name):
        el = soup.find(attrs={'itemprop': name})
        return _clean(el.get_text(' ')) if el else ''

    vals = {'name': '', 'grade': 'other'}
    title = soup.select_one('#partner_name')
    if title:
        badge = title.select_one('.badge')
        if badge:
            grade = _clean(badge.get_text()).lower()
            vals['grade'] = grade if grade in dict(GRADES) else 'other'
            badge.extract()
        vals['name'] = _clean(title.get_text(' '))
    vals['phone'] = prop('telephone')
    vals['email'] = prop('email')
    vals['website'] = prop('website')
    img = soup.find('img', attrs={'itemprop': 'image'})
    vals['logo_url'] = img.get('src') if img else ''

    # address: lines separated by <br/>; last line is the country,
    # the one before may be "<zip> <city>".
    street = soup.find(attrs={'itemprop': 'streetAddress'})
    lines = []
    if street:
        for br in street.find_all('br'):
            br.replace_with('\n')
        lines = [_clean(x) for x in street.get_text().split('\n') if _clean(x)]
    vals['country_name'] = lines.pop() if len(lines) > 1 else ''
    vals['zip'] = vals['city'] = ''
    if len(lines) > 1:
        m = re.match(r'^([\w-]*\d[\w-]*)\s+(.+)$', lines[-1])
        if m:
            vals['zip'], vals['city'] = m.group(1), m.group(2)
            lines.pop()
    vals['street'] = ', '.join(lines)

    # description ("About ...") and sidebar facts (industries, sizes)
    about = soup.find('h2', string=lambda t: t and t.strip().startswith('About')) or \
        next((h for h in soup.find_all('h2') if _clean(h.get_text()).startswith('About')), None)
    description = ''
    if about and about.parent:
        node = about.parent
        about.extract()
        description = _clean(node.get_text(' '))
    vals['description'] = description[:5000]
    stat = soup.select_one('.stat_size')
    sidebar = _clean(stat.parent.get_text(' ')) if stat and stat.parent else ''
    vals['sidebar'] = sidebar
    m = re.search(r'Average:\s*([\d.,]+)\s*users', sidebar)
    vals['avg_users'] = int(re.sub(r'\D', '', m.group(1))) if m else 0
    m = re.search(r'Largest:\s*([\d.,]+)\+?\s*users', sidebar)
    vals['max_users'] = int(re.sub(r'\D', '', m.group(1))) if m else 0
    return vals


class OdooPartnerScrapTag(models.Model):
    _name = 'odoo.partner.scrap.tag'
    _description = 'Scraped Partner Tag'
    _order = 'kind, name'

    name = fields.Char(required=True, translate=True)
    kind = fields.Selection([('industry', 'Industry'), ('service', 'Service'), ('category', 'Category')],
                            required=True, default='category')
    keywords = fields.Char(help='Comma-separated, case-insensitive keywords that assign this tag.')
    color = fields.Integer()

    _name_kind_uniq = models.Constraint('unique(name, kind)', 'This tag already exists.')

    def _matches(self, text):
        self.ensure_one()
        text = (text or '').lower()
        words = [w.strip().lower() for w in (self.keywords or '').split(',') if w.strip()]
        words.append((self.name or '').lower())
        return any(w and w in text for w in words)


class OdooPartnerScrap(models.Model):
    _name = 'odoo.partner.scrap'
    _description = 'Scraped Odoo Partner'
    _inherit = ['mail.thread']
    _order = 'grade, name'

    name = fields.Char(required=True, tracking=True)
    odoo_partner_id = fields.Integer(string='Odoo Partner ID', required=True, index=True, copy=False)
    slug = fields.Char()
    url = fields.Char(string='Odoo URL')
    grade = fields.Selection(GRADES, default='other', index=True, tracking=True)
    description = fields.Text()
    street = fields.Char()
    city = fields.Char()
    zip = fields.Char()
    country_id = fields.Many2one('res.country', index=True)
    phone = fields.Char()
    email = fields.Char()
    website = fields.Char()
    logo = fields.Image(max_width=256, max_height=256)
    industry_ids = fields.Many2many('odoo.partner.scrap.tag', 'odoo_partner_scrap_industry_rel',
                                    'scrap_id', 'tag_id', string='Industries',
                                    domain=[('kind', '=', 'industry')])
    service_ids = fields.Many2many('odoo.partner.scrap.tag', 'odoo_partner_scrap_service_rel',
                                   'scrap_id', 'tag_id', string='Services',
                                   domain=[('kind', '=', 'service')])
    category_ids = fields.Many2many('odoo.partner.scrap.tag', 'odoo_partner_scrap_category_rel',
                                    'scrap_id', 'tag_id', string='Categories',
                                    domain=[('kind', '=', 'category')])
    size = fields.Selection(SIZES, index=True)
    avg_users = fields.Integer(string='Average Users')
    max_users = fields.Integer(string='Largest Project Users')
    state = fields.Selection([('new', 'New'), ('reviewed', 'Reviewed'), ('converted', 'Converted'),
                              ('discarded', 'Discarded')], default='new', required=True,
                             index=True, tracking=True)
    lead_id = fields.Many2one('crm.lead', string='Lead', readonly=True, copy=False, ondelete='set null')
    raw_html_hash = fields.Char()
    last_scraped_at = fields.Datetime()

    _odoo_partner_id_uniq = models.Constraint(
        'unique(odoo_partner_id)', 'This Odoo partner has already been scraped.')

    # ------------------------------------------------------------------
    # Scraping / upsert
    # ------------------------------------------------------------------
    @api.model
    def _default_source_id(self):
        source_id = int(self.env['ir.config_parameter'].sudo().get_param('odoo_partner_scraper.source_id') or 0)
        if source_id and self.env['utm.source'].browse(source_id).exists():
            return source_id
        source = self.env.ref('odoo_partner_scraper.utm_source_odoo_partners', raise_if_not_found=False)
        return source.id if source else False

    @api.model
    def _size_from_users(self, avg_users):
        if not avg_users:
            return False
        if avg_users < 10:
            return 'micro'
        if avg_users < 50:
            return 'small'
        if avg_users < 250:
            return 'medium'
        return 'large'

    @api.model
    def _categorize(self, parsed):
        """Rule-based tags from the keyword map stored on odoo.partner.scrap.tag."""
        text = ' '.join([parsed.get('sidebar', ''), parsed.get('description', '')])
        result = {'industry': [], 'service': [], 'category': []}
        for tag in self.env['odoo.partner.scrap.tag'].search([]):
            if tag._matches(text):
                result[tag.kind].append(tag.id)
        return result

    @api.model
    def _upsert_from_html(self, url, html):
        """Create or update the partner behind ``url`` from its detail page HTML."""
        path = url.split('?')[0].replace(BASE_URL, '')
        m = re.search(r'/partners/([^/]+)-(\d+)$', path)
        if not m:
            raise UserError(self.env._("Unexpected partner URL: %s", url))
        slug, odoo_id = m.group(1), int(m.group(2))
        parsed = parse_detail(html)
        if not parsed['name']:
            raise UserError(self.env._("No partner name found on %s", url))
        country = False
        if parsed['country_name']:
            country = self.env['res.country'].search([('name', '=ilike', parsed['country_name'])], limit=1)
        tags = self._categorize(parsed)
        vals = {
            'name': parsed['name'], 'odoo_partner_id': odoo_id, 'slug': slug,
            'url': BASE_URL + path, 'grade': parsed['grade'],
            'description': parsed['description'], 'street': parsed['street'],
            'city': parsed['city'], 'zip': parsed['zip'], 'country_id': country.id if country else False,
            'phone': parsed['phone'], 'email': parsed['email'], 'website': parsed['website'],
            'avg_users': parsed['avg_users'], 'max_users': parsed['max_users'],
            'size': self._size_from_users(parsed['avg_users']),
            'industry_ids': [(6, 0, tags['industry'])],
            'service_ids': [(6, 0, tags['service'])],
            'category_ids': [(6, 0, tags['category'])],
            'raw_html_hash': hashlib.sha256(html.encode()).hexdigest(),
            'last_scraped_at': fields.Datetime.now(),
        }
        record = self.search([('odoo_partner_id', '=', odoo_id)], limit=1)
        if record:
            record.write(vals)
            return record, False
        return self.create(vals), True

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def action_mark_reviewed(self):
        self.filtered(lambda r: r.state == 'new').state = 'reviewed'

    def action_discard(self):
        self.filtered(lambda r: r.state != 'converted').state = 'discarded'

    def action_reset(self):
        self.filtered(lambda r: r.state in ('reviewed', 'discarded')).state = 'new'

    def _get_lead_tags(self):
        self.ensure_one()
        names = ['Odoo Partner']
        if self.grade:
            names.append('Odoo %s Partner' % dict(GRADES)[self.grade])
        names += (self.industry_ids | self.service_ids | self.category_ids).mapped('name')
        Tag = self.env['crm.tag']
        tags = Tag
        for name in names:
            tags |= Tag.search([('name', '=', name)], limit=1) or Tag.create({'name': name})
        return tags

    def action_convert_to_lead(self):
        """Create a lead for each record; already converted records are skipped."""
        use_lead = self.env.user.has_group('crm.group_use_lead')
        ctx = self.env.context
        leads = self.env['crm.lead']
        for rec in self:
            if rec.lead_id:
                leads |= rec.lead_id
                continue
            lead = self.env['crm.lead'].create({
                'name': rec.name,
                'type': 'lead' if use_lead else 'opportunity',
                'partner_name': rec.name,
                'email_from': rec.email,
                'phone': rec.phone,
                'website': rec.website,
                'street': rec.street,
                'city': rec.city,
                'zip': rec.zip,
                'country_id': rec.country_id.id,
                'description': '\n'.join(filter(None, [rec.description, rec.url])),
                'source_id': ctx.get('convert_source_id') or self._default_source_id(),
                'team_id': ctx.get('convert_team_id') or int(
                    self.env['ir.config_parameter'].sudo().get_param('odoo_partner_scraper.team_id') or 0) or False,
                'user_id': ctx.get('convert_user_id') or False,
                'tag_ids': [(6, 0, rec._get_lead_tags().ids)],
            })
            rec.write({'lead_id': lead.id, 'state': 'converted'})
            leads |= lead
        return leads

    def action_open_lead(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'crm.lead',
                'res_id': self.lead_id.id, 'view_mode': 'form'}
