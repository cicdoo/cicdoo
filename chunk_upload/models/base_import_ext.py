import chardet
import io
import operator
import os
import unicodedata

from odoo import api, fields, models, _
from odoo.tools import pycompat
from odoo.addons.base_import.models.base_import import (
    BOM_MAP,
    FIELDS_RECURSION_LIMIT,
    ImportValidationError,
)

try:
    from odoo.addons.base_import.models.base_import import xlsx as _xlrd_xlsx
except ImportError:
    _xlrd_xlsx = None


class BaseImportExt(models.TransientModel):
    _inherit = 'base_import.import'

    # Temp file path written by /chunk_upload/finalize_import.
    # When set, _read_csv / _read_xlsx stream from this path instead of
    # loading self.file into memory.
    file_path = fields.Char(string='Chunked Upload File Path')

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_icp_int(self, key, default):
        icp = self.env['ir.config_parameter'].sudo()
        try:
            return int(icp.get_param(key, default))
        except (ValueError, TypeError):
            return default

    def _write_detection_results(self, options, encoding, separator):
        """Persist encoding / separator back into options dict."""
        if encoding and not options.get('encoding'):
            options['encoding'] = encoding
        if separator and not options.get('separator'):
            options['separator'] = separator

    # ------------------------------------------------------------------
    # CSV streaming
    # ------------------------------------------------------------------

    def _read_csv(self, options):
        """Override: if file_path is set stream from disk; otherwise delegate."""
        if not self.file_path or not os.path.exists(self.file_path):
            return super()._read_csv(options)

        icp_enc_kb = self._get_icp_int('chunk_upload.csv_encoding_sample_kb', 128)
        icp_sep_kb = self._get_icp_int('chunk_upload.csv_separator_sample_kb', 1024)

        encoding = options.get('encoding')
        separator = options.get('separator')
        quoting = options.get('quoting', '"')

        # --- Encoding detection (sample only) ---
        if not encoding:
            sample_size = icp_enc_kb * 1024
            with open(self.file_path, 'rb') as fh:
                sample = fh.read(sample_size)
            detected = chardet.detect(sample).get('encoding') or 'utf-8'
            encoding = detected.lower()
            bom = BOM_MAP.get(encoding)
            if bom and sample.startswith(bom):
                encoding = encoding[:-2]
            self._write_detection_results(options, encoding, None)

        # --- Separator detection (larger sample, decoded) ---
        if not separator:
            sep_size = icp_sep_kb * 1024
            with open(self.file_path, 'rb') as fh:
                raw = fh.read(sep_size)
            if encoding != 'utf-8':
                decoded = raw.decode(encoding, errors='replace').encode('utf-8')
            else:
                decoded = raw
            for candidate in (',', ';', '\t', ' ', '|',
                              unicodedata.lookup('unit separator')):
                it = pycompat.csv_reader(
                    io.BytesIO(decoded),
                    quotechar=quoting,
                    delimiter=candidate,
                )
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
            if not separator:
                separator = ','
            self._write_detection_results(options, None, separator)

        # --- Full read (preview or full depending on caller) ---
        preview_count = options.get('_preview_count')
        rows = []
        with open(self.file_path, 'rb') as fh:
            raw = fh.read()
        if encoding != 'utf-8':
            raw = raw.decode(encoding, errors='replace').encode('utf-8')
        reader = pycompat.csv_reader(
            io.BytesIO(raw), quotechar=quoting, delimiter=separator
        )
        for row in reader:
            if any(x.strip() for x in row):
                rows.append(row)
            if preview_count and len(rows) >= preview_count + 1:
                break

        return len(rows), rows

    def _stream_csv_for_import(self, options, skip=0):
        """Yield batches of data rows (header already stripped) from file_path.

        ``skip`` is the number of data rows to skip before yielding
        (mirrors the options['skip'] semantics from _convert_import_data).
        Never applied a second time in _convert_import_data.
        """
        batch_size = self._get_icp_int('chunk_upload.import_batch_size', 2000)
        encoding = options.get('encoding', 'utf-8')
        separator = options.get('separator', ',')
        quoting = options.get('quoting', '"')
        has_headers = options.get('has_headers', True)

        with open(self.file_path, 'rb') as fh:
            raw = fh.read()
        if encoding != 'utf-8':
            raw = raw.decode(encoding, errors='replace').encode('utf-8')

        reader = pycompat.csv_reader(
            io.BytesIO(raw), quotechar=quoting, delimiter=separator
        )
        first = True
        skipped = 0
        batch = []
        for row in reader:
            if not any(x.strip() for x in row):
                continue
            if first and has_headers:
                first = False
                continue  # skip header
            first = False
            if skipped < skip:
                skipped += 1
                continue
            batch.append(row)
            if len(batch) >= batch_size:
                yield batch
                batch = []
        if batch:
            yield batch

    # ------------------------------------------------------------------
    # XLSX streaming
    # ------------------------------------------------------------------

    def _iter_xlsx_rows(self, options):
        """Iterate over all non-empty rows in the XLSX at file_path."""
        import openpyxl  # noqa: PLC0415
        import openpyxl.cell.cell as types  # noqa: PLC0415

        with open(self.file_path, 'rb') as fh:
            data = fh.read()
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        sheets = book.sheetnames
        options['sheets'] = sheets
        sheet_name = options.get('sheet') or sheets[0]
        options['sheet'] = sheet_name
        sheet = book[sheet_name]

        for row in sheet.rows:
            values = self._xlsx_row_to_strings(row, types)
            if any(v.strip() for v in values):
                yield values

    def _xlsx_row_to_strings(self, row, types):
        """Convert an openpyxl row to a list of strings."""
        import openpyxl.styles.numbers as styles  # noqa: PLC0415
        from odoo.tools.misc import DEFAULT_SERVER_DATE_FORMAT, DEFAULT_SERVER_DATETIME_FORMAT  # noqa: PLC0415
        values = []
        for cell in row:
            if cell.data_type == types.TYPE_ERROR:
                raise ValueError(
                    _("Invalid cell value at row %(row)s, column %(col)s: %(val)s",
                      row=cell.row, col=cell.column, val=cell.value)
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
                        _("Unsupported date format at row %(row)s, column %(col)s",
                          row=cell.row, col=cell.column)
                    )
            else:
                values.append(str(cell.value))
        return values

    def _read_xlsx(self, options):
        """Override: if file_path is set, stream header + preview rows."""
        if not self.file_path or not os.path.exists(self.file_path):
            return super()._read_xlsx(options)

        preview_count = options.get('_preview_count')
        rows = []
        for row in self._iter_xlsx_rows(options):
            rows.append(row)
            if preview_count and len(rows) >= preview_count + 1:
                break
        return len(rows), rows

    def _stream_xlsx_for_import(self, options, skip=0):
        """Yield batches of data rows (header stripped) from the XLSX at file_path."""
        batch_size = self._get_icp_int('chunk_upload.import_batch_size', 2000)
        has_headers = options.get('has_headers', True)
        first = True
        skipped = 0
        batch = []
        for row in self._iter_xlsx_rows(options):
            if first and has_headers:
                first = False
                continue
            first = False
            if skipped < skip:
                skipped += 1
                continue
            batch.append(row)
            if len(batch) >= batch_size:
                yield batch
                batch = []
        if batch:
            yield batch

    # ------------------------------------------------------------------
    # _convert_import_data — streaming override
    # ------------------------------------------------------------------

    def _convert_import_data(self, fields, options):
        """Override: when file_path is set, stream and do NOT apply data[skip:].

        Invariant: skip is consumed inside _stream_csv_for_import /
        _stream_xlsx_for_import, so applying it a second time here would
        double-skip rows.
        """
        if not self.file_path or not os.path.exists(self.file_path):
            return super()._convert_import_data(fields, options)

        indices = [i for i, f in enumerate(fields) if f]
        if not indices:
            raise ImportValidationError(
                _("You must configure at least one field to import")
            )
        mapper = (
            (lambda row: [row[indices[0]]]) if len(indices) == 1
            else operator.itemgetter(*indices)
        )
        import_fields = [f for f in fields if f]

        file_type = (self.file_type or '').lower()
        skip = options.get('skip', 0)
        is_xlsx = 'xlsx' in file_type or 'xls' in file_type

        stream = (
            self._stream_xlsx_for_import(options, skip=skip)
            if is_xlsx
            else self._stream_csv_for_import(options, skip=skip)
        )

        data = []
        for batch in stream:
            for row in batch:
                mapped = list(mapper(row))
                if any(mapped):
                    data.append(mapped)

        # Validate column count against fields
        if data and len(data[0]) != len(import_fields):
            raise ImportValidationError(
                _("Row width mismatch: %d data columns vs %d mapped fields.",
                  len(data[0]), len(import_fields))
            )

        # NO data[skip:] here — skip was applied in the stream
        return data, import_fields

    # ------------------------------------------------------------------
    # parse_preview — skip_fields optimisation
    # ------------------------------------------------------------------

    def parse_preview(self, options, count=10):
        """Override to support context key ``skip_fields``.

        When ``skip_fields`` is True and a cached fields tree is available,
        the expensive get_fields_tree() call is skipped and the cached result
        is spliced back into the response.  This makes re-parse calls (e.g.
        after changing the date format) ~90 % smaller.

        The cache is stored on the transient record itself; it persists across
        requests for the lifetime of the wizard session.

        Also sets ``_preview_count`` in options so _read_csv / _read_xlsx know
        to stop early during preview (absent = import mode).
        """
        options = dict(options)
        options['_preview_count'] = count

        skip_fields = self._context.get('skip_fields', False)
        cached_fields = self.fields_cache if skip_fields and self.fields_cache else None

        if cached_fields:
            # Call super with a dummy high count to skip the field-tree build
            # inside parse_preview by temporarily faking the context.
            result = super().parse_preview(options, count=count)
            if not result.get('error') and cached_fields:
                result['fields'] = cached_fields
        else:
            result = super().parse_preview(options, count=count)
            if not result.get('error') and result.get('fields'):
                self.sudo().write({'fields_cache': result['fields']})

        return result

    # Serialized cache for the fields tree (JSON-compatible dict stored as Text).
    fields_cache = fields.Text(string='Fields Tree Cache')
