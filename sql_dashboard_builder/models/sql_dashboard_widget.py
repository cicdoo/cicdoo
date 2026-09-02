import logging

from odoo import _, api, fields, models

_logger = logging.getLogger(__name__)

TABLE_ROW_LIMIT = 200
CHART_ROW_LIMIT = 500
SLICE_TYPES = ('pie', 'doughnut', 'polarArea')


class SqlDashboardWidget(models.Model):
    _name = 'sql.dashboard.widget'
    _description = 'SQL Dashboard Widget'
    _order = 'column_index, sequence, id'

    dashboard_id = fields.Many2one('sql.dashboard.dashboard', required=True, ondelete='cascade')
    query_id = fields.Many2one('sql.report.query', required=True, ondelete='restrict')
    title = fields.Char(help="Overrides the query name as the widget title.")
    widget_type = fields.Selection([
        ('table', 'Table'),
        ('kpi', 'KPI'),
        ('bar', 'Bar Chart'),
        ('line', 'Line Chart'),
        ('pie', 'Pie Chart'),
        ('doughnut', 'Doughnut Chart'),
        ('radar', 'Radar Chart'),
        ('polarArea', 'Polar Area Chart'),
        ('bubble', 'Bubble Chart'),
        ('scatter', 'Scatter Chart'),
        ('gauge', 'Gauge Chart'),
    ], required=True, default='table')
    column_index = fields.Integer(default=0)
    sequence = fields.Integer(default=10)
    size = fields.Selection([
        ('s', 'Small'),
        ('m', 'Medium'),
        ('l', 'Large'),
        ('full', 'Full Width'),
    ], required=True, default='m')
    config = fields.Json(default=dict,
                          help="{'x_field': key, 'measures': [key,...], 'kpi_format': "
                               "'number'|'currency'|'percent'}")

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if 'column_index' not in vals:
                vals['column_index'] = 0
        return super().create(vals_list)

    def get_widget_data(self):
        self.ensure_one()
        limit = TABLE_ROW_LIMIT if self.widget_type == 'table' else CHART_ROW_LIMIT
        try:
            result = self.query_id._execute(limit=limit)
        except Exception as e:
            _logger.warning("Widget %s failed to load data: %s", self.id, e)
            return {'error': str(e)}
        return self._shape(result)

    def _shape(self, result):
        self.ensure_one()
        columns = result.get('columns') or []
        rows = result.get('rows') or []
        config = self.config or {}

        if self.widget_type == 'table':
            return {'columns': columns, 'rows': rows}

        if self.widget_type == 'kpi':
            measure_keys = [c['key'] for c in columns if c.get('type') == 'measure']
            if not measure_keys and columns:
                measure_keys = [columns[-1]['key']]
            configured = (config.get('measures') or [None])[0]
            key = configured or (measure_keys[0] if measure_keys else None)
            value = rows[0].get(key) if rows and key else None
            label = next((c['label'] for c in columns if c['key'] == key), key)
            return {'value': value, 'label': label, 'format': config.get('kpi_format') or 'number'}

        if self.widget_type == 'gauge':
            measure_keys = [c['key'] for c in columns if c.get('type') == 'measure']
            if not measure_keys and columns:
                measure_keys = [columns[-1]['key']]
            configured = (config.get('measures') or [None])[0]
            key = configured or (measure_keys[0] if measure_keys else None)
            value = rows[0].get(key) if rows and key else None
            label = next((c['label'] for c in columns if c['key'] == key), key)
            return {
                'value': value,
                'label': label,
                'min': config.get('gauge_min', 0),
                'max': config.get('gauge_max', 100),
            }

        if self.widget_type in ('scatter', 'bubble'):
            x_key = config.get('x_measure')
            y_key = config.get('y_measure')
            r_key = config.get('r_measure') if self.widget_type == 'bubble' else None
            series_field = config.get('series_field')
            groups = {}
            for row in rows:
                groups.setdefault(row.get(series_field) if series_field else None, []).append(row)
            datasets = []
            for name, grouped_rows in groups.items():
                points = []
                for row in grouped_rows:
                    point = {'x': row.get(x_key), 'y': row.get(y_key)}
                    if r_key:
                        point['r'] = row.get(r_key)
                    points.append(point)
                datasets.append({
                    'label': name if name not in (None, False) else _('Series'),
                    'data': points,
                })
            return {'datasets': datasets}

        # bar / line / pie / doughnut / radar / polarArea
        x_field = config.get('x_field') or (columns[0]['key'] if columns else None)
        measure_keys = config.get('measures') or [
            c['key'] for c in columns if c.get('type') == 'measure'
        ]
        if not measure_keys and len(columns) > 1:
            measure_keys = [columns[1]['key']]
        if self.widget_type in SLICE_TYPES:
            measure_keys = measure_keys[:1]

        labels = [row.get(x_field) for row in rows] if x_field else []
        datasets = []
        for key in measure_keys:
            label = next((c['label'] for c in columns if c['key'] == key), key)
            datasets.append({
                'label': label,
                'key': key,
                'data': [row.get(key) for row in rows],
            })
        return {'labels': labels, 'datasets': datasets}

    def get_widget_payload(self):
        self.ensure_one()
        data = self.get_widget_data()
        return {
            'id': self.id,
            'title': self.title or self.query_id.name,
            'widget_type': self.widget_type,
            'column_index': self.column_index,
            'sequence': self.sequence,
            'size': self.size,
            'query_id': self.query_id.id,
            'config': self.config,
            'data': data,
        }
