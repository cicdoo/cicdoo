# Odoo Partners Scraper

Crawls the public directory https://www.odoo.com/partners?country_all=1 in the background
(cron `Odoo Partner Scraper: process queue`, re-triggered while a run is active) into
`odoo.partner.scrap`, categorizes partners (grade, country, industries, services, size) and
converts them to `crm.lead`.

- Start: CRM > Odoo Partners > Scrape Now. Settings: Settings > Partner Scraper.
- Categorization is rule-based; keywords live in `odoo.partner.scrap.tag` records (editable).
- Polite: custom User-Agent, 1 s delay, page cap (default 250), retries on 429/5xx.
- Leads are created as `lead` only if the CRM leads setting is on, otherwise as `opportunity`.
- Parsing depends on the current site markup; the site needs an `Accept` header or it stalls.
- Industries come from the partner's sidebar breakdown, so they can be broad.
