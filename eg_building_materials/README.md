# eg_building_materials

Sets up **Delta Building Materials S.A.E.** (fictitious name, placeholder) as an Egyptian
building-materials trading and light-manufacturing company on Odoo 19 Enterprise.

## What it does
`models/seed*.py` holds one idempotent seeding routine (`eg.bm.seed.run`) that is called from
`data/seed_data.xml` on install and on every upgrade. Every record it creates is registered
under an xml id of this module, so re-running never duplicates anything. It is not tied to the
Odoo "demo data" flag: the instance this was built for runs with `without_demo = True`.

| Area | Content |
| --- | --- |
| Company | Main company converted: Egypt, EGP (USD/EUR active with sample rates), tax id, commercial register, 31 December fiscal year-end |
| Accounting | `l10n_eg` chart and taxes (14% VAT, 0.5/1/3/5% withholding, table/schedule, stamp), CIB/NBE/cash journals, bank accounts, payment terms (30/60 days, 50% advance), B2B/B2C/exempt fiscal positions, analytic plans (sites, departments), automated (real-time) average-cost valuation, opening balance entry, monthly depreciation, rent/electricity bills, bank charges, employee expenses |
| Catalogue | 8 categories, 35 products + 2 services, bag/ton/m³/m² units, lot-tracked cement and tiles, 12 customers, 8+2 suppliers with tax ids / commercial registers / governorates |
| Stock | Main warehouse (10th of Ramadan) with sub-locations, Alexandria branch, opening stock |
| Trade | 14 purchase orders (received, billed, partly or fully paid), 24 sales orders (quotation, confirmed, delivered/invoiced, paid / partly paid / overdue) |
| Manufacturing | BoMs for ready-mix mortar, tile adhesive and gypsum plaster, 4 done manufacturing orders |
| POS | Showroom point of sale with cash and card payment methods |
| HR | 8 departments, 15 jobs, 48 h/week Sat-Thu calendar (Friday off), 2026 public holidays, leave types (annual 21/30, casual 6, sick, Hajj, unpaid), 20 employees (national ids, social-insurance numbers, bank accounts, contracts), allocations, leaves, attendance |
| Payroll | `l10n_eg_hr_payroll` structure used as-is, linked to the Salaries journal and accounts; 3 monthly pay runs validated with posted journal entries |
| Translations | Arabic (`ar_001`) names for key departments, jobs, categories, leave types, journals, payment terms and products |

## Assumptions / caveats
- The company name, all tax ids, commercial register numbers, national ids and bank accounts are fictitious.
- Social-insurance ceiling (`SI_CEILING` in `seed_employees.py`), income-tax brackets and end-of-service rules
  come from Odoo's `l10n_eg_hr_payroll`; review them against the current official schedules before real use.
- Islamic holiday dates are astronomical estimates and move by a day or two.
- The ETA e-invoicing module (`l10n_eg_edi_eta`) is not installed: it needs Egyptian Tax Authority credentials.
- Odoo 19 has no `hr_contract` module (contracts are versions on the employee), so it is not a dependency.
- Staging use only: installing this module rewrites the main company.
