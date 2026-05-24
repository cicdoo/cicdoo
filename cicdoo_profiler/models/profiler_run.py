import cProfile
import json
import logging
import os
import re
import subprocess
import tempfile
import time

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

_SAFE_NAME_RE = re.compile(r'[^A-Za-z0-9._-]+')
_RENDER_TIMEOUT = 60  # seconds, hard cap for gprof2dot|dot pipeline


def _render_svg(prof_path, svg_path):
    """Run gprof2dot | dot. Returns True on success, never raises."""
    try:
        p1 = subprocess.Popen(
            ['gprof2dot', '-f', 'pstats', prof_path, '-n', '0.5', '-e', '0.1'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError:
        _logger.warning("gprof2dot not on PATH; skipping SVG render. "
                        "Install with: pip install gprof2dot")
        return False
    except Exception:
        _logger.exception("Failed to launch gprof2dot")
        return False

    try:
        p2 = subprocess.Popen(
            ['dot', '-Tsvg', '-o', svg_path],
            stdin=p1.stdout,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError:
        _logger.warning("Graphviz `dot` not on PATH; skipping SVG render. "
                        "Install with: apt-get install graphviz")
        p1.kill()
        p1.wait(timeout=5)
        return False
    except Exception:
        _logger.exception("Failed to launch dot")
        p1.kill()
        p1.wait(timeout=5)
        return False

    p1.stdout.close()
    try:
        _, dot_err = p2.communicate(timeout=_RENDER_TIMEOUT)
        _, gp_err = p1.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        _logger.warning("SVG render timed out after %ss", _RENDER_TIMEOUT)
        p2.kill()
        p1.kill()
        return False

    if p1.returncode != 0:
        _logger.warning("gprof2dot exited %s: %s",
                        p1.returncode, (gp_err or b'').decode('utf-8', 'replace'))
        return False
    if p2.returncode != 0:
        _logger.warning("dot exited %s: %s",
                        p2.returncode, (dot_err or b'').decode('utf-8', 'replace'))
        return False
    return True


class CicdooProfilerRun(models.Model):
    _name = 'cicdoo.profiler.run'
    _description = 'Profiler Run'
    _order = 'id desc'

    name = fields.Char(compute='_compute_name', store=True)
    model_id = fields.Many2one('ir.model', required=True, ondelete='cascade')
    model_name = fields.Char(related='model_id.model', store=True, readonly=True)
    method_name = fields.Char(required=True)
    record_ids_text = fields.Char(
        string='Record IDs',
        help="Comma-separated IDs to call the method on. "
             "Leave empty to call on an empty recordset (e.g. for @api.model methods).",
    )
    args_json = fields.Text(
        string='Args (JSON)',
        help="Positional arguments as a JSON array, e.g. [[('state','=','sale')], ['product_id'], ['amount_total:sum']]",
    )
    kwargs_json = fields.Text(
        string='Kwargs (JSON)',
        help="Keyword arguments as a JSON object, e.g. {\"limit\": 80}",
    )
    state = fields.Selection(
        [('draft', 'Draft'), ('done', 'Done'), ('failed', 'Failed')],
        default='draft', required=True, readonly=True,
    )
    started_at = fields.Datetime(readonly=True)
    duration_seconds = fields.Float(readonly=True, digits=(12, 4))
    error = fields.Text(readonly=True)
    prof_attachment_id = fields.Many2one(
        'ir.attachment', string='cProfile dump', readonly=True, ondelete='set null',
    )
    svg_attachment_id = fields.Many2one(
        'ir.attachment', string='Callgraph SVG', readonly=True, ondelete='set null',
    )

    @api.depends('model_name', 'method_name', 'started_at')
    def _compute_name(self):
        for run in self:
            stamp = fields.Datetime.to_string(run.started_at) if run.started_at else _('pending')
            run.name = '%s.%s @ %s' % (run.model_name or '?', run.method_name or '?', stamp)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        ctx = self.env.context
        active_model = ctx.get('active_model')
        if active_model and 'model_id' in fields_list and not res.get('model_id'):
            model = self.env['ir.model'].sudo().search([('model', '=', active_model)], limit=1)
            if model:
                res['model_id'] = model.id
        if 'record_ids_text' in fields_list and not res.get('record_ids_text'):
            ids = ctx.get('active_ids') or ([ctx['active_id']] if ctx.get('active_id') else [])
            if ids:
                res['record_ids_text'] = ','.join(str(i) for i in ids)
        return res

    def _parse_record_ids(self):
        self.ensure_one()
        if not self.record_ids_text:
            return []
        try:
            return [int(p.strip()) for p in self.record_ids_text.split(',') if p.strip()]
        except ValueError:
            raise UserError(_("Record IDs must be a comma-separated list of integers."))

    def _parse_call_args(self):
        self.ensure_one()
        args = []
        kwargs = {}
        if self.args_json:
            try:
                args = json.loads(self.args_json)
                if not isinstance(args, list):
                    raise ValueError("must be a JSON array")
            except (ValueError, TypeError) as e:
                raise UserError(_("Args (JSON) is invalid: %s", e))
        if self.kwargs_json:
            try:
                kwargs = json.loads(self.kwargs_json)
                if not isinstance(kwargs, dict):
                    raise ValueError("must be a JSON object")
            except (ValueError, TypeError) as e:
                raise UserError(_("Kwargs (JSON) is invalid: %s", e))
        return args, kwargs

    def _resolve_target(self):
        self.ensure_one()
        if self.model_name not in self.env:
            raise UserError(_("Unknown model %s", self.model_name))
        target = self.env[self.model_name]
        ids = self._parse_record_ids()
        if ids:
            target = target.browse(ids).exists()
            missing = sorted(set(ids) - set(target.ids))
            if missing:
                raise UserError(_("Records not found in %(model)s: %(ids)s",
                                  model=self.model_name, ids=missing))
        if not hasattr(target, self.method_name):
            raise UserError(_("%(model)s has no method %(method)s",
                              model=self.model_name, method=self.method_name))
        method = getattr(target, self.method_name)
        if not callable(method):
            raise UserError(_("%(model)s.%(method)s is not callable",
                              model=self.model_name, method=self.method_name))
        return method

    def _attach(self, name, raw_bytes, mimetype):
        return self.env['ir.attachment'].create({
            'name': name,
            'raw': raw_bytes,
            'res_model': self._name,
            'res_id': self.id,
            'mimetype': mimetype,
        })

    def action_run(self):
        self.ensure_one()
        method = self._resolve_target()
        args, kwargs = self._parse_call_args()

        self.write({'state': 'draft', 'started_at': fields.Datetime.now(),
                    'error': False, 'duration_seconds': 0.0})

        profiler = cProfile.Profile()
        result = None
        error = None
        t0 = time.monotonic()
        try:
            with self.env.cr.savepoint():
                profiler.enable()
                try:
                    result = method(*args, **kwargs)
                finally:
                    profiler.disable()
        except Exception as e:
            error = '%s: %s' % (type(e).__name__, e)
            _logger.exception("Profiled call %s.%s raised", self.model_name, self.method_name)

        duration = time.monotonic() - t0
        vals = {'duration_seconds': duration,
                'state': 'failed' if error else 'done',
                'error': error or False}

        safe = _SAFE_NAME_RE.sub('_', '%s_%s' % (self.model_name, self.method_name))
        ts_int = int(time.time())
        with tempfile.TemporaryDirectory() as tmp:
            prof_path = os.path.join(tmp, '%s_%s.prof' % (safe, ts_int))
            svg_path = os.path.join(tmp, '%s_%s.svg' % (safe, ts_int))
            try:
                profiler.dump_stats(prof_path)
            except Exception:
                _logger.exception("Failed to dump cProfile stats")
                prof_path = None

            if prof_path and os.path.exists(prof_path):
                with open(prof_path, 'rb') as f:
                    prof_att = self._attach(os.path.basename(prof_path),
                                            f.read(), 'application/octet-stream')
                vals['prof_attachment_id'] = prof_att.id

                if _render_svg(prof_path, svg_path) and os.path.exists(svg_path):
                    with open(svg_path, 'rb') as f:
                        svg_att = self._attach(os.path.basename(svg_path),
                                               f.read(), 'image/svg+xml')
                    vals['svg_attachment_id'] = svg_att.id

        self.write(vals)

        # If the profiled call returned a window action (e.g. a wizard the user
        # must interact with), honor it so the original flow is preserved.
        if not error and isinstance(result, dict) and result.get('type') == 'ir.actions.act_window':
            return result

        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'current',
        }
