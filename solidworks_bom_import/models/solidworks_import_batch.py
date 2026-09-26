import base64
import csv
import io
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

try:
    import openpyxl
except ImportError:  # pragma: no cover - declared in external_dependencies
    openpyxl = None

# Canonical column name -> accepted header aliases (matched case-insensitively).
COLUMN_ALIASES = {
    'part_number': ('part number', 'part_number', 'partnumber', 'pn'),
    'parent_part_number': ('parent part number', 'parent_part_number', 'parent', 'parent pn'),
    'quantity': ('quantity', 'qty'),
    'uom_name': ('uom', 'unit of measure', 'unit', 'uom_name'),
    'length': ('length', 'length (mm)', 'l'),
    'width': ('width', 'width (mm)', 'w'),
    'height': ('height', 'height (mm)', 'h'),
    'weight': ('weight', 'weight (kg)', 'mass'),
    'material': ('material',),
}
REQUIRED_COLUMNS = ('part_number',)
FLOAT_COLUMNS = ('quantity', 'length', 'width', 'height', 'weight')


class SolidworksImportBatch(models.Model):
    _name = 'solidworks.import.batch'
    _description = 'SolidWorks BOM Import Batch'
    _order = 'id desc'

    name = fields.Char(compute='_compute_name', store=True)
    file = fields.Binary(string="File", required=True, attachment=True)
    filename = fields.Char(string="Filename")
    state = fields.Selection(
        [('draft', 'Draft'), ('done', 'Done'), ('failed', 'Failed')],
        default='draft', required=True,
    )
    error = fields.Text(readonly=True)
    line_ids = fields.One2many('solidworks.import.line', 'batch_id', string="Lines")

    matched_count = fields.Integer(compute='_compute_counts')
    unmatched_count = fields.Integer(compute='_compute_counts')
    applied_count = fields.Integer(compute='_compute_counts')
    error_count = fields.Integer(compute='_compute_counts')

    @api.depends('filename', 'create_date')
    def _compute_name(self):
        for batch in self:
            stamp = fields.Datetime.to_string(batch.create_date) if batch.create_date else _('pending')
            batch.name = '%s @ %s' % (batch.filename or '?', stamp)

    def _compute_counts(self):
        counts_by_batch = {}
        if self.ids:
            groups = self.env['solidworks.import.line']._read_group(
                [('batch_id', 'in', self.ids)],
                groupby=['batch_id', 'state'],
                aggregates=['__count'],
            )
            for batch, state, count in groups:
                counts_by_batch.setdefault(batch.id, {})[state] = count
        for batch in self:
            c = counts_by_batch.get(batch.id, {})
            batch.matched_count = c.get('matched', 0)
            batch.unmatched_count = c.get('unmatched', 0)
            batch.applied_count = c.get('applied', 0)
            batch.error_count = c.get('error', 0)

    # ── Import ───────────────────────────────────────────────────────────────
    def action_import(self):
        self.ensure_one()
        if not self.file:
            raise UserError(_("Please attach a file to import first."))

        try:
            rows = self._parse_file()
        except UserError:
            raise
        except Exception as e:
            _logger.exception('SolidWorks import batch %s failed to parse', self.id)
            self.write({'state': 'failed', 'error': str(e)})
            return

        self.line_ids.unlink()
        Line = self.env['solidworks.import.line']
        for index, row in enumerate(rows, start=1):
            line = Line.create({
                'batch_id': self.id,
                'sequence': index,
                'part_number': row.get('part_number'),
                'parent_part_number': row.get('parent_part_number'),
                'quantity': row.get('quantity') or 1.0,
                'uom_name': row.get('uom_name'),
                'length': row.get('length'),
                'width': row.get('width'),
                'height': row.get('height'),
                'weight': row.get('weight'),
                'material': row.get('material'),
            })
            line._match()
            line._apply()

        self.write({'state': 'done', 'error': False})

    # ── Parsing ──────────────────────────────────────────────────────────────
    def _parse_file(self):
        self.ensure_one()
        name = (self.filename or '').lower()
        raw = base64.b64decode(self.file)
        if name.endswith('.xlsx'):
            rows = self._parse_xlsx(raw)
        else:
            rows = self._parse_csv(raw)
        return rows

    @api.model
    def _canonical_headers(self, headers):
        """Maps each raw header cell to its canonical column name, or None."""
        lookup = {}
        for canonical, aliases in COLUMN_ALIASES.items():
            for alias in aliases:
                lookup[alias] = canonical
        canonical_headers = []
        for header in headers:
            key = (header or '').strip().lower()
            canonical_headers.append(lookup.get(key))
        missing = [col for col in REQUIRED_COLUMNS if col not in canonical_headers]
        if missing:
            raise UserError(_(
                "The file is missing required column(s): %s",
                ', '.join(missing),
            ))
        return canonical_headers

    @api.model
    def _coerce_row(self, row):
        for col in FLOAT_COLUMNS:
            value = row.get(col)
            if value in (None, ''):
                row[col] = False
                continue
            try:
                row[col] = float(value)
            except (TypeError, ValueError):
                row[col] = False
        for col in ('part_number', 'parent_part_number', 'uom_name', 'material'):
            value = row.get(col)
            row[col] = str(value).strip() if value not in (None, '') else False
        return row

    def _parse_csv(self, raw):
        text = raw.decode('utf-8-sig', errors='replace')
        reader = csv.reader(io.StringIO(text))
        try:
            headers = next(reader)
        except StopIteration:
            return []
        canonical_headers = self._canonical_headers(headers)
        rows = []
        for raw_row in reader:
            if not any(cell.strip() for cell in raw_row):
                continue
            row = {}
            for col_name, value in zip(canonical_headers, raw_row):
                if col_name:
                    row[col_name] = value
            rows.append(self._coerce_row(row))
        return rows

    def _parse_xlsx(self, raw):
        if openpyxl is None:
            raise UserError(_("The 'openpyxl' Python package is required to import .xlsx files."))
        workbook = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        sheet = workbook.active
        rows_iter = sheet.iter_rows(values_only=True)
        try:
            headers = next(rows_iter)
        except StopIteration:
            return []
        canonical_headers = self._canonical_headers([str(h) if h is not None else '' for h in headers])
        rows = []
        for raw_row in rows_iter:
            if raw_row is None or not any(cell not in (None, '') for cell in raw_row):
                continue
            row = {}
            for col_name, value in zip(canonical_headers, raw_row):
                if col_name:
                    row[col_name] = value
            rows.append(self._coerce_row(row))
        return rows
