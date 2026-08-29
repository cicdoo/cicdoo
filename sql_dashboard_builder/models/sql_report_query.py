import logging
import re
import time
from contextlib import closing

from psycopg2 import sql as psql

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError

_logger = logging.getLogger(__name__)

MANAGER_GROUP = 'sql_dashboard_builder.group_sql_report_manager'

FORBIDDEN_KEYWORDS = [
    'INSERT', 'UPDATE', 'DELETE', 'DROP', 'ALTER', 'TRUNCATE', 'GRANT', 'REVOKE',
    'CREATE', 'COPY', 'CALL', 'EXECUTE', 'DO', 'VACUUM', 'REINDEX', 'SET', 'RESET',
    'LISTEN', 'NOTIFY', 'LOCK', 'MERGE', 'COMMIT', 'ROLLBACK', 'SAVEPOINT',
    'PG_SLEEP', 'DBLINK', 'PG_READ_FILE', 'PG_READ_BINARY_FILE', 'LO_IMPORT', 'LO_EXPORT',
]
FORBIDDEN_RE = re.compile(r'\b(' + '|'.join(FORBIDDEN_KEYWORDS) + r')\b', re.IGNORECASE)

ALLOWED_BUILDER_TYPES = (
    'char', 'text', 'integer', 'float', 'monetary', 'boolean',
    'date', 'datetime', 'selection', 'many2one',
)
ALLOWED_AGGREGATES = ('sum', 'avg', 'min', 'max', 'count')
ALLOWED_FILTER_OPERATORS = (
    '=', '!=', '>', '<', '>=', '<=', 'like', 'ilike', 'not ilike', 'in', 'not in', '=?',
)


class SqlReportQuery(models.Model):
    _name = 'sql.report.query'
    _description = 'SQL Report Query'
    _order = 'name'

    name = fields.Char(required=True)
    description = fields.Text()
    active = fields.Boolean(default=True)

    query_mode = fields.Selection([
        ('builder', 'Visual Builder'),
        ('sql', 'Raw SQL'),
    ], required=True, default='builder')

    model_id = fields.Many2one('ir.model', string="Model",
                                help="Model used by the visual builder.")
    model_name = fields.Char(related='model_id.model', string="Model Technical Name", store=False)
    builder_spec = fields.Json(string="Builder Spec", default=dict,
                                help="{'rows': [...], 'columns': [...], "
                                     "'measures': [{'field','agg','label'}], "
                                     "'filters': [{'field','operator','value'}]}")

    sql_text = fields.Text(string="SQL Query",
                            help="A single read-only SELECT/WITH statement.")

    group_ids = fields.Many2many('res.groups', string="Visible To",
                                  help="Groups allowed to run this query. Empty means every "
                                       "SQL Report user.")

    column_ids = fields.One2many('sql.report.query.column', 'query_id', string="Output Columns")

    last_run_uid = fields.Many2one('res.users', string="Last Run By", readonly=True)
    last_run_at = fields.Datetime(string="Last Run At", readonly=True)
    last_run_duration = fields.Float(string="Last Run Duration (s)", readonly=True)
    last_run_error = fields.Text(string="Last Run Error", readonly=True)
    last_run_row_count = fields.Integer(string="Last Run Row Count", readonly=True)

    @api.constrains('query_mode', 'model_id', 'sql_text')
    def _check_query_mode_requirements(self):
        for query in self:
            if query.query_mode == 'builder' and not query.model_id:
                raise ValidationError(_("Select a model for the visual builder."))
            if query.query_mode == 'sql' and not query.sql_text:
                raise ValidationError(_("Enter a SQL query."))

    # ------------------------------------------------------------------
    # Access control: only managers may touch raw SQL
    # ------------------------------------------------------------------
    def _touches_sql(self, vals):
        return 'sql_text' in vals or vals.get('query_mode') == 'sql'

    @api.model_create_multi
    def create(self, vals_list):
        is_manager = self.env.user.has_group(MANAGER_GROUP)
        for vals in vals_list:
            if self._touches_sql(vals) and not is_manager:
                raise AccessError(_("Only members of the SQL Report Manager group may "
                                     "create or edit raw SQL queries."))
            if vals.get('sql_text'):
                vals['sql_text'] = self._validate_sql_text(vals['sql_text'])
        return super().create(vals_list)

    def write(self, vals):
        if self._touches_sql(vals) and not self.env.user.has_group(MANAGER_GROUP):
            raise AccessError(_("Only members of the SQL Report Manager group may "
                                 "create or edit raw SQL queries."))
        if vals.get('sql_text'):
            vals['sql_text'] = self._validate_sql_text(vals['sql_text'])
        return super().write(vals)

    # ------------------------------------------------------------------
    # SQL-mode validation
    # ------------------------------------------------------------------
    def _validate_sql_text(self, sql_text):
        """Structural validation + EXPLAIN-only syntax check.

        Runs inside a savepoint that is always rolled back: EXPLAIN (without
        ANALYZE) never executes the query, so this only validates the plan.
        """
        if not sql_text or not sql_text.strip():
            raise ValidationError(_("SQL text cannot be empty."))
        text = sql_text.strip()
        if text.endswith(';'):
            text = text[:-1]

        self._check_single_statement(text)

        first_token = self._first_token(text)
        if first_token not in ('SELECT', 'WITH'):
            raise ValidationError(_("Only SELECT or WITH statements are allowed."))

        if FORBIDDEN_RE.search(text):
            raise ValidationError(_("The query contains a forbidden keyword."))

        with closing(self.env.cr.savepoint()):
            try:
                self.env.cr.execute(
                    psql.SQL("EXPLAIN (FORMAT JSON) {}").format(psql.SQL(text))
                )
            except Exception as e:
                raise ValidationError(_("Invalid SQL query: %s", e)) from e

        return text

    @staticmethod
    def _check_single_statement(text):
        """Hand-rolled scanner: reject any ';' outside quotes/comments."""
        i, n = 0, len(text)
        state = 'normal'
        while i < n:
            c = text[i]
            nxt = text[i + 1] if i + 1 < n else ''
            if state == 'normal':
                if c == "'":
                    state = 'single'
                elif c == '"':
                    state = 'double'
                elif c == '-' and nxt == '-':
                    state = 'line_comment'
                    i += 1
                elif c == '/' and nxt == '*':
                    state = 'block_comment'
                    i += 1
                elif c == ';':
                    raise ValidationError(_("Only a single SQL statement is allowed."))
            elif state == 'single':
                if c == "'" and nxt == "'":
                    i += 1
                elif c == "'":
                    state = 'normal'
            elif state == 'double':
                if c == '"' and nxt == '"':
                    i += 1
                elif c == '"':
                    state = 'normal'
            elif state == 'line_comment':
                if c == '\n':
                    state = 'normal'
            elif state == 'block_comment':
                if c == '*' and nxt == '/':
                    state = 'normal'
                    i += 1
            i += 1
        if state in ('single', 'double'):
            raise ValidationError(_("Unterminated string literal in query."))

    @staticmethod
    def _first_token(text):
        i, n = 0, len(text)
        while i < n:
            if text[i].isspace():
                i += 1
            elif text[i] == '-' and i + 1 < n and text[i + 1] == '-':
                j = text.find('\n', i)
                i = n if j == -1 else j + 1
            elif text[i] == '/' and i + 1 < n and text[i + 1] == '*':
                j = text.find('*/', i + 2)
                i = n if j == -1 else j + 2
            else:
                break
        m = re.match(r'[A-Za-z_]+', text[i:])
        return m.group(0).upper() if m else ''

    # ------------------------------------------------------------------
    # Builder-mode field introspection
    # ------------------------------------------------------------------
    def _get_builder_fields(self, model_name):
        """Return {field_name: {label, type}} for fields usable by the builder."""
        IrModelFields = self.env['ir.model.fields'].sudo()
        recs = IrModelFields.search([
            ('model', '=', model_name),
            ('store', '=', True),
            ('ttype', 'in', list(ALLOWED_BUILDER_TYPES)),
        ])
        return {
            r.name: {'label': r.field_description or r.name, 'type': r.ttype}
            for r in recs
        }

    @api.model
    def get_sql_schema_info(self):
        """RPC-friendly table/column list for the raw-SQL editor's autocomplete.

        Restricted to managers: it lets a user fish for table/column names
        that visual-builder-only users have no other way to discover.
        """
        if not self.env.user.has_group(MANAGER_GROUP):
            raise AccessError(_("Only members of the SQL Report Manager group may "
                                 "introspect the database schema."))
        self.env.cr.execute("""
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
            ORDER BY table_name, ordinal_position
        """)
        tables = {}
        for table_name, column_name in self.env.cr.fetchall():
            tables.setdefault(table_name, []).append(column_name)
        return [{'table': name, 'columns': cols} for name, cols in tables.items()]

    @api.model
    def validate_sql_text(self, sql_text):
        """RPC-friendly validation of free-typed SQL that hasn't been saved yet."""
        if not self.env.user.has_group(MANAGER_GROUP):
            raise AccessError(_("Only members of the SQL Report Manager group may "
                                 "validate raw SQL queries."))
        self._validate_sql_text(sql_text)
        return True

    @api.model
    def get_model_fields(self, model_name):
        """RPC-friendly version for the query builder widget."""
        if not model_name or model_name not in self.env:
            return []
        self.env[model_name].check_access_rights('read')
        fields_map = self._get_builder_fields(model_name)
        return [
            {'name': name, 'label': info['label'], 'type': info['type']}
            for name, info in sorted(fields_map.items(), key=lambda kv: kv[1]['label'])
        ]

    def _build_domain_from_filters(self, filters, valid_fields):
        domain = []
        for f in filters:
            fname = f.get('field')
            operator = f.get('operator', '=')
            value = f.get('value')
            if fname not in valid_fields:
                raise UserError(_("Unknown filter field: %s", fname))
            if operator not in ALLOWED_FILTER_OPERATORS:
                raise UserError(_("Unsupported filter operator: %s", operator))
            if operator in ('in', 'not in') and not isinstance(value, list):
                value = [value]
            domain.append((fname, operator, value))
        return domain

    def _execute_builder(self, limit):
        self.ensure_one()
        if not self.model_id:
            raise UserError(_("Select a model for this query."))
        model_name = self.model_id.sudo().model
        Model = self.env[model_name]
        Model.check_access_rights('read')

        valid_fields = self._get_builder_fields(model_name)
        spec = self.builder_spec or {}

        groupby = []
        for fname in list(spec.get('rows') or []) + list(spec.get('columns') or []):
            if fname not in valid_fields:
                raise UserError(_("Unknown field: %s", fname))
            groupby.append(fname)

        read_fields = []
        measure_meta = []
        has_count = False
        for idx, m in enumerate(spec.get('measures') or []):
            fname = m.get('field')
            agg = (m.get('agg') or 'sum').lower()
            if agg not in ALLOWED_AGGREGATES:
                raise UserError(_("Unsupported aggregation: %s", agg))
            if not fname or agg == 'count':
                measure_meta.append({'key': '__count', 'label': m.get('label') or _('Count')})
                has_count = True
                continue
            if fname not in valid_fields:
                raise UserError(_("Unknown field: %s", fname))
            alias = 'm%d' % idx
            read_fields.append('%s:%s(%s)' % (alias, agg, fname))
            measure_meta.append({'key': alias, 'label': m.get('label') or valid_fields[fname]['label']})

        if not groupby and not read_fields and not has_count:
            raise UserError(_("Add at least one row, column, or measure to the builder."))

        domain = self._build_domain_from_filters(spec.get('filters') or [], valid_fields)

        groups = Model.read_group(domain, read_fields, groupby, limit=limit, lazy=False)

        rows = []
        for g in groups:
            row = {}
            for fname in groupby:
                val = g.get(fname)
                if isinstance(val, (list, tuple)) and len(val) == 2:
                    val = val[1]
                row[fname] = val
            for meta in measure_meta:
                row[meta['key']] = g.get(meta['key'])
            rows.append(row)

        columns = [
            {'key': fname, 'label': valid_fields[fname]['label'], 'type': valid_fields[fname]['type']}
            for fname in groupby
        ] + [
            {'key': meta['key'], 'label': meta['label'], 'type': 'measure'}
            for meta in measure_meta
        ]
        return {'columns': columns, 'rows': rows}

    # ------------------------------------------------------------------
    # SQL-mode execution
    # ------------------------------------------------------------------
    def _execute_sql(self, limit, timeout_ms):
        self.ensure_one()
        if self.group_ids and not (self.group_ids & self.env.user.groups_id):
            raise AccessError(_("You are not allowed to run this query."))

        query = psql.SQL("SELECT * FROM ({}) AS _sdb_q LIMIT %s").format(psql.SQL(self.sql_text))
        cr = self.env.cr
        columns, rows = [], []
        with closing(cr.savepoint()):
            cr.execute("SET LOCAL statement_timeout = %s", (timeout_ms,))
            cr.execute(query, (limit,))
            columns = [d[0] for d in cr.description] if cr.description else []
            rows = cr.fetchall()

        col_defs = [{'key': c, 'label': c, 'type': False} for c in columns]
        return {
            'columns': col_defs,
            'rows': [dict(zip(columns, r)) for r in rows],
        }

    # ------------------------------------------------------------------
    # Shared entry point
    # ------------------------------------------------------------------
    def _execute(self, limit=None):
        self.ensure_one()
        ICP = self.env['ir.config_parameter'].sudo()
        max_rows = int(ICP.get_param('sql_dashboard_builder.max_rows', 10000))
        timeout_ms = int(ICP.get_param('sql_dashboard_builder.statement_timeout_ms', 10000))
        limit = min(limit, max_rows) if limit else max_rows

        t0 = time.time()
        error = None
        result = {'columns': [], 'rows': []}
        try:
            if self.query_mode == 'sql':
                result = self._execute_sql(limit, timeout_ms)
            else:
                result = self._execute_builder(limit)
            return result
        except Exception as e:
            error = str(e)
            raise
        finally:
            duration = time.time() - t0
            self.sudo().write({
                'last_run_uid': self.env.uid,
                'last_run_at': fields.Datetime.now(),
                'last_run_duration': duration,
                'last_run_error': error,
                'last_run_row_count': len(result.get('rows') or []),
            })
            _logger.info(
                "sql.report.query(%s) run by uid=%s mode=%s duration=%.3fs rows=%s error=%s",
                self.id, self.env.uid, self.query_mode, duration,
                len(result.get('rows') or []), error,
            )
            if result.get('columns'):
                self.sudo()._sync_columns(result['columns'])

    def _sync_columns(self, columns):
        self.ensure_one()
        self.column_ids.unlink()
        self.env['sql.report.query.column'].create([
            {
                'query_id': self.id,
                'name': col['key'],
                'label': col['label'],
                'sequence': idx,
                'field_type': col.get('type') or False,
            }
            for idx, col in enumerate(columns)
        ])

    def get_preview_data(self, limit=50):
        """RPC-friendly preview, called directly from the query builder widget."""
        self.ensure_one()
        return self._execute(limit=limit)

    def action_validate(self):
        """Raises a ValidationError/UserError on failure; the RPC layer shows it.
        A plain return means the query is valid."""
        self.ensure_one()
        if self.query_mode == 'sql':
            self._validate_sql_text(self.sql_text)
        else:
            self._execute_builder(limit=1)
        return True
