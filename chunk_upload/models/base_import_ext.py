import csv
import io
import operator
import unicodedata

import chardet

from odoo import _, api, fields, models, tools
from odoo.addons.base_import.models.base_import import (
    BOM_MAP,
    FIELDS_RECURSION_LIMIT,
    ImportValidationError,
    xlsx as _xlrd_xlsx,
)

try:
    from openpyxl import load_workbook as _openpyxl_load
except ImportError:
    _openpyxl_load = None


class BaseImportImport(models.TransientModel):
    _inherit = 'base_import.import'

    detected_encoding = fields.Char(string='Detected Encoding')
    detected_separator = fields.Char(string='Detected Separator')

    def _write_detection_results(self, encoding, separator):
        self.env.cr.execute(
            "UPDATE base_import_import SET detected_encoding=%s, detected_separator=%s WHERE id=%s",
            (encoding, separator, self.id),
        )
        self.invalidate_recordset(['detected_encoding', 'detected_separator'])

    @api.model
    @tools.ormcache('model', 'depth', 'self.env.lang')
    def get_fields_tree(self, model, depth=FIELDS_RECURSION_LIMIT):
        return super().get_fields_tree(model, depth)

    def _read_csv(self, options):
        csv_data = self.file or b''
        if not csv_data:
            return ()

        quoting = options.get('quoting', '"')
        if len(quoting) != 1:
            raise ValueError(
                _("Error while importing records: "
                  "Text Delimiter should be a single character.")
            )

        # -- Encoding: detect from a configurable byte sample --
        newly_detected = False
        encoding = options.get('encoding') or self.detected_encoding
        if not encoding:
            icp = self.env['ir.config_parameter'].sudo()
            try:
                enc_kb = int(icp.get_param('chunk_upload.csv_encoding_sample_kb') or 128)
            except (ValueError, TypeError):
                enc_kb = 128
            detected = chardet.detect(csv_data[:enc_kb * 1024])
            encoding = (detected.get('encoding') or 'utf-8').lower()
            bom = BOM_MAP.get(encoding)
            if bom and csv_data.startswith(bom):
                encoding = encoding[:-2]
            newly_detected = True
        options['encoding'] = encoding

        try:
            csv_data[:4096].decode(encoding)
        except (UnicodeDecodeError, LookupError):
            return super()._read_csv(options)

        # -- Separator: detect from a configurable decoded sample --
        separator = options.get('separator') or self.detected_separator
        if not separator:
            icp = self.env['ir.config_parameter'].sudo()
            try:
                sep_kb = int(icp.get_param('chunk_upload.csv_separator_sample_kb') or 1024)
            except (ValueError, TypeError):
                sep_kb = 1024
            sample_text = csv_data[:sep_kb * 1024].decode(encoding, errors='replace')
            separator = ','
            for candidate in (',', ';', '\t', ' ', '|',
                              unicodedata.lookup('unit separator')):
                it = csv.reader(io.StringIO(sample_text),
                                quotechar=quoting, delimiter=candidate)
                w = None
                for row in it:
                    width = len(row)
                    if w is None:
                        w = width
                    if width == 1 or width != w:
                        break
                else:
                    separator = candidate
                    break
            newly_detected = True
        options['separator'] = separator

        if newly_detected:
            self._write_detection_results(encoding, separator)

        def _make_reader():
            return csv.reader(
                io.TextIOWrapper(io.BytesIO(csv_data), encoding=encoding, newline=''),
                quotechar=quoting,
                delimiter=separator,
            )

        # Import mode
        stream_skip = options.get('_stream_skip')
        stream_limit = options.get('_stream_limit')
        if stream_skip is not None or stream_limit is not None:
            return self._stream_csv_for_import(
                _make_reader(), options, stream_skip or 0, stream_limit,
            )

        # Preview mode
        total_lines = csv_data.count(b'\n')
        batch_cutoff = options.get('limit') or 0
        preview_count = options.get('_preview_count', 10)
        rows_needed = (batch_cutoff + preview_count) if batch_cutoff else (preview_count + 10)

        partial_rows = []
        for row in _make_reader():
            if any(cell.strip() for cell in row):
                partial_rows.append(row)
            if len(partial_rows) >= rows_needed:
                break

        options['_fast_file_length'] = total_lines
        return total_lines, partial_rows

    @staticmethod
    def _stream_csv_for_import(reader, options, stream_skip, stream_limit):
        has_headers = options.get('has_headers', False)
        result = []
        data_seen = 0

        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            if not result and has_headers:
                result.append(row)
                continue
            if data_seen < stream_skip:
                data_seen += 1
                continue
            result.append(row)
            data_seen += 1
            if stream_limit and (data_seen - stream_skip) >= stream_limit:
                break

        total = stream_skip + len(result) - (1 if has_headers and result else 0)
        return total, result

    def _read_xlsx(self, options):
        if _xlrd_xlsx:               # xlrd < 2 — let base handle it
            return self._read_xls(options)
        if not _openpyxl_load:
            return super()._read_xlsx(options)

        book = _openpyxl_load(
            io.BytesIO(self.file or b''),
            read_only=True,
            data_only=True,
        )
        try:
            sheets = options['sheets'] = book.sheetnames
            sheet_name = options['sheet'] = options.get('sheet') or sheets[0]
            sheet = book[sheet_name]
            declared_total = sheet.max_row

            stream_skip = options.get('_stream_skip')
            stream_limit = options.get('_stream_limit')

            if stream_skip is not None or stream_limit is not None:
                result, total = self._stream_xlsx_for_import(
                    sheet, options, stream_skip or 0, stream_limit,
                )
                return total, result

            batch_cutoff = options.get('limit') or 0
            preview_count = options.get('_preview_count', 10)
            rows_needed = (batch_cutoff + preview_count) if batch_cutoff else (preview_count + 10)
            rows, row_count = self._iter_xlsx_rows(sheet, rows_needed)
        finally:
            book.close()

        total = declared_total if declared_total is not None else row_count
        options['_fast_file_length'] = total
        return total, rows

    def _iter_xlsx_rows(self, sheet, limit=None):
        rows = []
        for rowx, row in enumerate(sheet.rows, 1):
            values = self._xlsx_row_to_strings(row, rowx)
            if values is None:
                continue
            rows.append(values)
            if limit and len(rows) >= limit:
                break
        return rows, len(rows)

    def _stream_xlsx_for_import(self, sheet, options, stream_skip, stream_limit):
        has_headers = options.get('has_headers', False)
        result = []
        data_seen = 0
        for rowx, row in enumerate(sheet.rows, 1):
            values = self._xlsx_row_to_strings(row, rowx)
            if values is None:
                continue
            if not result and has_headers:
                result.append(values)
                continue
            if data_seen < stream_skip:
                data_seen += 1
                continue
            result.append(values)
            data_seen += 1
            if stream_limit and (data_seen - stream_skip) >= stream_limit:
                break
        total = stream_skip + len(result) - (1 if has_headers and result else 0)
        return result, total

    def _xlsx_row_to_strings(self, row, rowx):
        """Returns None for fully-empty rows; raises ValueError for error cells."""
        import openpyxl.cell.cell as types
        import openpyxl.styles.numbers as styles
        from odoo.tools import DEFAULT_SERVER_DATE_FORMAT, DEFAULT_SERVER_DATETIME_FORMAT

        values = []
        for colx, cell in enumerate(row, 1):
            if cell.data_type is types.TYPE_ERROR:
                raise ValueError(
                    _("Invalid cell value at row %(row)s, column %(col)s: %(val)s",
                      row=rowx, col=colx, val=cell.value)
                )
            if cell.value is None:
                values.append('')
            elif isinstance(cell.value, float):
                values.append(str(int(cell.value)) if cell.value % 1 == 0 else str(cell.value))
            elif cell.is_date:
                d_fmt = styles.is_datetime(cell.number_format)
                if d_fmt == 'datetime':
                    values.append(cell.value.strftime(DEFAULT_SERVER_DATETIME_FORMAT))
                elif d_fmt == 'date':
                    values.append(cell.value.strftime(DEFAULT_SERVER_DATE_FORMAT))
                else:
                    raise ValueError(
                        _("Unsupported date format %(fmt)s at row %(row)s col %(col)s",
                          fmt=cell.number_format, row=rowx, col=colx)
                    )
            else:
                values.append(str(cell.value))
        if not any(v.strip() for v in values):
            return None
        return values

    def _convert_import_data(self, fields, options):
        indices = [i for i, f in enumerate(fields) if f]
        if not indices:
            raise ImportValidationError(_("You must configure at least one field to import"))

        import_fields = [f for f in fields if f]
        mapper = (
            (lambda row: [row[indices[0]]]) if len(indices) == 1
            else operator.itemgetter(*indices)
        )

        skip = options.get('skip', 0) or 0

        icp = self.env['ir.config_parameter'].sudo()
        try:
            server_batch = int(icp.get_param('chunk_upload.import_batch_size') or 0)
        except (ValueError, TypeError):
            server_batch = 0
        limit = server_batch if server_batch > 0 else (options.get('limit') or None)

        opts = {k: v for k, v in options.items() if k != '_preview_count'}
        opts['_stream_skip'] = skip
        opts['_stream_limit'] = limit

        _file_length, rows = self._read_file(opts)

        if not rows:
            raise ImportValidationError(_("Import file has no content or is corrupt"))
        if len(rows[0]) != len(fields):
            raise ImportValidationError(
                _("Row width mismatch: header has %(h)d columns, first row has %(r)d.",
                  h=len(fields), r=len(rows[0]))
            )

        if options.get('has_headers'):
            rows = rows[1:]

        data = [list(row) for row in map(mapper, rows) if any(row)]
        return data, import_fields

    def parse_preview(self, options, count=10):
        skip_fields = bool(self.env.context.get('skip_fields'))
        opts = dict(options, _preview_count=count)
        result = super().parse_preview(opts, count)
        if not result.get('error'):
            if '_fast_file_length' in opts:
                result['file_length'] = opts['_fast_file_length']
            if skip_fields:
                result.pop('fields', None)
        return result
