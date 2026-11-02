# -*- coding: utf-8 -*-
"""
Performance extensions for base_import.import.

All improvements are applied via model inheritance — Odoo core is never touched.

1. ormcache on get_fields_tree
   The recursive fields_get tree is identical for every user of the same model
   and language.  Rebuilding it on every parse_preview call is the single
   biggest latency source.  A cache hit converts dozens of DB queries to zero.

2. Lazy encoding & separator detection — detect once, store on the record
   chardet scans the entire byte buffer; separator detection does up to six
   full CSV passes.  Both ran on every parse_preview call in the original code.
   We detect lazily on the FIRST _read_csv call, persist both values, and
   inject them on all subsequent parses.  No detection at upload time, so
   finalize_import and set_file remain fast.

3. Streaming CSV reader for parse_preview
   The original _read_csv materialises every row regardless of file size.
   parse_preview needs at most (count + batch_cutoff) rows.  We stream the
   CSV reader and stop early; total line count is a fast newline scan.

4. skip_fields on parse_preview
   When the user changes an import option the full field-tree was re-sent even
   though the browser already has it.  Passing skip_fields (via ORM context)
   omits 'fields' from the response (~90 % of payload); the JS layer restores
   the cached copy before handing the result to _onLoadSuccess.

5. Streaming XLSX reader (read_only=True) for parse_preview
   load_workbook() without read_only=True parses every sheet into RAM at once,
   causing OOM on large report exports.  read_only=True uses a streaming XML
   parser and accesses only the one sheet needed.  The same partial-row
   early-stop from optimisation 3 is applied so preview never reads more rows
   than necessary.

6. Streaming CSV reader for execute_import (batch import)
   _convert_import_data previously read ALL rows then sliced data[skip:].
   For a 100 k-row file processed in 2 000-row batches that means 100 k rows
   in RAM per batch iteration.  We now inject _stream_skip / _stream_limit
   hints into options so _read_csv skips directly to the right offset in the
   CSV generator and stops after exactly limit rows — reducing peak RAM to one
   batch worth of rows at a time.

7. Streaming XLSX reader for execute_import
   Same skip-ahead + early-stop applied to _read_xlsx (read_only=True) so
   large XLSX files are also processed one batch at a time without ever
   loading the full workbook into memory.
"""

import csv
import io
import operator
import unicodedata

import chardet

from odoo import api, fields, models, tools
from odoo.addons.base_import.models.base_import import (
    BOM_MAP,
    FIELDS_RECURSION_LIMIT,
    ImportValidationError,
    xlsx as _xlrd_xlsx,         # truthy when xlrd < 2 handles XLSX natively
)
from odoo.exceptions import UserError
from odoo.tools import DEFAULT_SERVER_DATE_FORMAT, DEFAULT_SERVER_DATETIME_FORMAT
from odoo.tools.translate import _

try:
    from openpyxl import load_workbook as _openpyxl_load
    import openpyxl.cell.cell as _openpyxl_types
    import openpyxl.styles.numbers as _openpyxl_styles
except ImportError:
    _openpyxl_load = None
    _openpyxl_types = None
    _openpyxl_styles = None


class BaseImportImport(models.TransientModel):
    _inherit = 'base_import.import'

    # ------------------------------------------------------------------
    # Optimisation 2 – stored detection results (populated lazily)
    # ------------------------------------------------------------------
    detected_encoding = fields.Char(string='Detected Encoding')
    detected_separator = fields.Char(string='Detected Separator')

    def _write_detection_results(self, encoding, separator):
        """Persist detection results via raw SQL to avoid ORM overhead
        and to prevent re-entering any write() overrides."""
        self.env.cr.execute(
            """
            UPDATE base_import_import
               SET detected_encoding = %s,
                   detected_separator = %s
             WHERE id = %s
            """,
            (encoding, separator, self.id),
        )
        self.invalidate_recordset(['detected_encoding', 'detected_separator'])

    # ------------------------------------------------------------------
    # Optimisation 1 – cache the fields tree per (model, depth, lang)
    # ------------------------------------------------------------------

    @api.model
    @tools.ormcache('model', 'depth', 'self.env.lang', 'self.env.uid')
    def get_fields_tree(self, model, depth=FIELDS_RECURSION_LIMIT):
        """Cached wrapper around the parent implementation.

        The tree comes from fields_get, which hides fields restricted by
        ``groups=``; it therefore depends on the user as well as on model,
        recursion depth and language, and the cache is keyed by uid too.
        Odoo clears the cache automatically on module install / update.
        """
        return super().get_fields_tree(model, depth)

    # ------------------------------------------------------------------
    # Optimisation 3 & 6 – streaming CSV reader
    # ------------------------------------------------------------------

    def _read_csv(self, options):
        """Optimised, streaming CSV reader.

        Memory strategy
        ---------------
        Large files previously caused MemoryError because the entire file was
        decoded to a Python string (180 MB → 180 MB string) and then multiple
        io.StringIO copies were made — one per separator candidate and one for
        line counting.

        We now avoid materialising the full decoded string at any point:
        - Encoding  : chardet on the first 128 KB only (always sufficient).
        - Separator : decoded 1 MB sample — separator is consistent throughout.
        - Line count: byte scan (csv_data.count(b'\\n')) — zero extra allocation.
        - CSV read  : io.BytesIO + io.TextIOWrapper — lazy char decoding,
                      one BytesIO copy of the raw bytes (unavoidable), but no
                      second large decoded-string copy.

        Modes
        -----
        Preview (_preview_count set by parse_preview):
          Reads at most (batch_cutoff + _preview_count) rows then stops.

        Import (_stream_skip / _stream_limit set by _convert_import_data):
          Skips _stream_skip data rows then reads at most _stream_limit rows.
          The header is always included first for column-width validation.
        """
        csv_data = self.file or b''
        if not csv_data:
            return ()

        quoting = options.get('quoting', '"')
        if len(quoting) != 1:
            raise UserError(
                _("Error while importing records: "
                  "Text Delimiter should be a single character.")
            )

        # -- Encoding: detect from a configurable byte sample ---------
        # ir.config_parameter: chunk_upload.csv_encoding_sample_kb (default 128)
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

        # Validate encoding with a small probe before committing.
        try:
            csv_data[:4096].decode(encoding)
        except (UnicodeDecodeError, LookupError):
            return super()._read_csv(options)

        # -- Separator: detect from a configurable decoded sample ------
        # ir.config_parameter: chunk_upload.csv_separator_sample_kb (default 1024)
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
                it = csv.reader(
                    io.StringIO(sample_text),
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
            newly_detected = True
        options['separator'] = separator

        if newly_detected:
            self._write_detection_results(encoding, separator)

        def _make_reader():
            """Return a fresh csv.reader backed by a lazy TextIOWrapper.

            Each call creates one BytesIO copy of csv_data (unavoidable) but
            does NOT create a full decoded-string copy — TextIOWrapper decodes
            lazily as the csv.reader pulls lines.
            """
            return csv.reader(
                io.TextIOWrapper(
                    io.BytesIO(csv_data),
                    encoding=encoding,
                    newline='',
                ),
                quotechar=quoting,
                delimiter=separator,
            )

        # -- Import mode: skip ahead and stop early --------------------
        stream_skip = options.get('_stream_skip')
        stream_limit = options.get('_stream_limit')
        if stream_skip is not None or stream_limit is not None:
            return self._stream_csv_for_import(
                _make_reader(), options, stream_skip or 0, stream_limit,
            )

        # -- Preview mode: fast line count + partial parse -------------
        # Count lines via a byte scan — no decoding, no extra allocation.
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
        """Stream CSV rows for a single import batch.

        Returns [header_row (if has_headers), data_row_0 … data_row_{limit-1}].
        The caller (_convert_import_data) must NOT apply options['skip'] again —
        it is already consumed here.
        """
        has_headers = options.get('has_headers', False)
        result = []
        data_seen = 0   # non-empty data rows seen after the header

        for row in reader:
            if not any(cell.strip() for cell in row):
                continue

            # First non-empty row: header or first data row
            if not result and has_headers:
                result.append(row)   # always keep header for width validation
                continue

            # Skip data rows until we reach the desired offset
            if data_seen < stream_skip:
                data_seen += 1
                continue

            result.append(row)
            data_seen += 1

            if stream_limit and (data_seen - stream_skip) >= stream_limit:
                break

        # Synthetic total: exact for the rows we read, good enough for import
        total = (stream_skip + len(result) - (1 if has_headers and result else 0))
        return total, result

    # ------------------------------------------------------------------
    # Optimisation 5 & 7 – streaming XLSX reader (read_only=True)
    # ------------------------------------------------------------------

    def _read_xlsx(self, options):
        """Streaming XLSX reader using openpyxl read_only mode.

        The default load_workbook() (without read_only=True) parses every
        sheet's XML into RAM before you access a single cell — catastrophic
        for large report exports.  read_only=True uses a lazy SAX parser and
        only materialises rows as you iterate, dramatically reducing peak RAM.

        Preview mode: reads at most (batch_cutoff + _preview_count) rows, then
        stops.  fast total = sheet.max_row (from the dimension XML attribute).

        Import mode: honours _stream_skip / _stream_limit exactly like
        _stream_csv_for_import so only one batch-worth of rows is ever held in
        memory at once.

        Falls through to the original xlrd path when xlrd < 2 is installed
        (same condition as the base implementation).
        """
        if _xlrd_xlsx:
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

            # max_row from the <dimension> attribute; may be None for some files.
            declared_total = sheet.max_row

            stream_skip = options.get('_stream_skip')
            stream_limit = options.get('_stream_limit')

            if stream_skip is not None or stream_limit is not None:
                # Import mode
                result, total = self._stream_xlsx_for_import(
                    sheet, options, stream_skip or 0, stream_limit,
                )
                return total, result

            # Preview mode
            batch_cutoff = options.get('limit') or 0
            preview_count = options.get('_preview_count', 10)
            rows_needed = (
                (batch_cutoff + preview_count) if batch_cutoff
                else (preview_count + 10)
            )

            rows, row_count = self._iter_xlsx_rows(sheet, rows_needed)
        finally:
            book.close()

        total = declared_total if declared_total is not None else row_count
        options['_fast_file_length'] = total
        return total, rows

    def _iter_xlsx_rows(self, sheet, limit=None):
        """Convert openpyxl ReadOnlyCell rows to string lists, stopping early."""
        rows = []
        for rowx, row in enumerate(sheet.rows, 1):
            values = self._xlsx_row_to_strings(row, rowx)
            if values is None:
                continue  # empty row
            rows.append(values)
            if limit and len(rows) >= limit:
                break
        return rows, len(rows)

    def _stream_xlsx_for_import(self, sheet, options, stream_skip, stream_limit):
        """Stream XLSX rows for a single import batch (mirrors _stream_csv_for_import)."""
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
        """Convert a row of ReadOnlyCell objects to a list of strings.

        Returns None for fully empty rows.
        Raises ValueError for error-type cells (mirrors base implementation).
        """
        values = []
        for colx, cell in enumerate(row, 1):
            if cell.data_type is _openpyxl_types.TYPE_ERROR:
                raise ValueError(
                    _("Invalid cell value at row %(row)s, column %(col)s: %(cell_value)s",
                      row=rowx, col=colx, cell_value=cell.value)
                )
            if cell.value is None:
                values.append('')
            elif isinstance(cell.value, float):
                values.append(
                    str(int(cell.value)) if cell.value % 1 == 0
                    else str(cell.value)
                )
            elif cell.is_date:
                d_fmt = _openpyxl_styles.is_datetime(cell.number_format)
                if d_fmt == 'datetime':
                    values.append(cell.value.strftime(DEFAULT_SERVER_DATETIME_FORMAT))
                elif d_fmt == 'date':
                    values.append(cell.value.strftime(DEFAULT_SERVER_DATE_FORMAT))
                else:
                    raise ValueError(
                        _("Invalid cell format at row %(row)s, column %(col)s: "
                          "%(cell_value)s, with format: %(cell_format)s, "
                          "as (%(format_type)s) formats are not supported.",
                          row=rowx, col=colx, cell_value=cell.value,
                          cell_format=cell.number_format, format_type=d_fmt)
                    )
            else:
                values.append(str(cell.value))

        if not any(v.strip() for v in values):
            return None
        return values

    # ------------------------------------------------------------------
    # Optimisation 6 & 7 – streaming _convert_import_data
    # ------------------------------------------------------------------

    def _convert_import_data(self, fields, options):
        """Streaming _convert_import_data.

        Injects _stream_skip / _stream_limit into a copy of options before
        calling _read_file so that _read_csv / _read_xlsx fetch only the rows
        needed for this batch.  The rows are already offset-corrected, so the
        original data[skip:] slice is NOT applied again.
        """
        indices = [i for i, f in enumerate(fields) if f]
        if not indices:
            raise ImportValidationError(
                _("You must configure at least one field to import")
            )

        import_fields = [f for f in fields if f]
        mapper = (
            (lambda row: [row[indices[0]]]) if len(indices) == 1
            else operator.itemgetter(*indices)
        )

        skip = options.get('skip', 0) or 0

        # Allow administrators to cap or set the batch size server-side via:
        #   Settings → Technical → System Parameters → chunk_upload.import_batch_size
        # When set, this overrides whatever limit the browser sends.
        icp = self.env['ir.config_parameter'].sudo()
        try:
            server_batch = int(icp.get_param('chunk_upload.import_batch_size') or 0)
        except (ValueError, TypeError):
            server_batch = 0
        limit = server_batch if server_batch > 0 else (options.get('limit') or None)

        # Pass streaming hints to _read_csv / _read_xlsx.
        # _preview_count must be absent so those methods take the import path.
        opts = {k: v for k, v in options.items() if k != '_preview_count'}
        opts['_stream_skip'] = skip
        opts['_stream_limit'] = limit

        _file_length, rows = self._read_file(opts)

        if not rows:
            raise ImportValidationError(_("Import file has no content or is corrupt"))

        if len(rows[0]) != len(fields):
            raise ImportValidationError(
                _(
                    "Error while importing records: all rows should be of the "
                    "same size, but the title row has %(title_row_entries)d "
                    "entries while the first row has %(first_row_entries)d. "
                    "You may need to change the separator character.",
                    title_row_entries=len(fields),
                    first_row_entries=len(rows[0]),
                ),
            )

        if options.get('has_headers'):
            rows = rows[1:]

        # skip is already applied inside _read_csv / _read_xlsx — do NOT slice again.
        data = [list(row) for row in map(mapper, rows) if any(row)]
        return data, import_fields

    # ------------------------------------------------------------------
    # Optimisation 3, 4, 5 – parse_preview wrapper
    # ------------------------------------------------------------------

    def parse_preview(self, options, count=10):
        """Extended parse_preview.

        skip_fields is communicated via the ORM context key 'skip_fields'
        rather than as a positional argument, keeping the signature identical
        to the base class so subclasses with a fixed two-argument signature
        (e.g. AccountBankStmtImportCSV) are never broken.

        Corrects 'file_length' when _read_csv / _read_xlsx return a partial row
        list alongside the fast total stored in options['_fast_file_length'].
        """
        skip_fields = bool(self.env.context.get('skip_fields'))

        opts = dict(options, _preview_count=count)

        result = super().parse_preview(opts, count)

        if not result.get('error'):
            if '_fast_file_length' in opts:
                result['file_length'] = opts['_fast_file_length']
            if skip_fields:
                result.pop('fields', None)

        return result
