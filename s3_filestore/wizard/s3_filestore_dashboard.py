from odoo import api, fields, models


class S3FilestoreDashboard(models.TransientModel):
    _name = 's3.filestore.dashboard'
    _description = "S3 Filestore Sync Dashboard"

    total_count = fields.Integer(compute='_compute_counts')
    synced_count = fields.Integer(compute='_compute_counts')
    pending_count = fields.Integer(compute='_compute_counts')
    sync_progress = fields.Float(compute='_compute_counts')
    storage_backend = fields.Char(compute='_compute_counts')

    sync_state = fields.Selection(
        [('idle', "Idle"), ('running', "Running"), ('done', "Done")],
        compute='_compute_sync_params',
    )
    sync_started_at = fields.Datetime(compute='_compute_sync_params')
    sync_finished_at = fields.Datetime(compute='_compute_sync_params')
    sync_failed_count = fields.Integer(compute='_compute_sync_params')
    sync_last_error = fields.Text(compute='_compute_sync_params')

    @api.depends()
    def _compute_counts(self):
        Attachment = self.env['ir.attachment']
        total = Attachment.search_count([('type', '=', 'binary')])
        synced = Attachment.search_count([
            ('type', '=', 'binary'), ('store_fname', 'like', 's3://%'),
        ])
        pending = Attachment.search_count(Attachment._get_pending_s3_domain()) \
            if Attachment._storage() == 's3' else 0
        for dashboard in self:
            dashboard.total_count = total
            dashboard.synced_count = synced
            dashboard.pending_count = pending
            dashboard.sync_progress = (synced / total * 100) if total else 0.0
            dashboard.storage_backend = Attachment._storage()

    @api.depends()
    def _compute_sync_params(self):
        icp = self.env['ir.config_parameter'].sudo()
        state = icp.get_param('s3_filestore.sync_state', 'idle')
        started_at = icp.get_param('s3_filestore.sync_started_at')
        finished_at = icp.get_param('s3_filestore.sync_finished_at')
        failed_count = int(icp.get_param('s3_filestore.sync_failed_count', '0') or '0')
        last_error = icp.get_param('s3_filestore.sync_last_error', '')
        for dashboard in self:
            dashboard.sync_state = state
            dashboard.sync_started_at = started_at or False
            dashboard.sync_finished_at = finished_at or False
            dashboard.sync_failed_count = failed_count
            dashboard.sync_last_error = last_error

    def _reopen(self):
        return {
            'type': 'ir.actions.act_window',
            'res_model': 's3.filestore.dashboard',
            'view_mode': 'form',
            'target': 'current',
            'res_id': self.id,
        }

    def action_sync_now(self):
        self.ensure_one()
        icp = self.env['ir.config_parameter'].sudo()
        if icp.get_param('s3_filestore.sync_state') == 'running':
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': "S3 Filestore",
                    'message': "A sync is already running.",
                    'type': 'warning',
                    'next': self._reopen(),
                },
            }

        icp.set_param('s3_filestore.sync_state', 'running')
        icp.set_param('s3_filestore.sync_started_at', fields.Datetime.now())
        icp.set_param('s3_filestore.sync_failed_count', '0')
        icp.set_param('s3_filestore.sync_last_error', '')

        self.env.ref('s3_filestore.ir_cron_sync_to_s3')._trigger()

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': "S3 Filestore",
                'message': "Sync started in background — refresh this dashboard to track progress.",
                'type': 'success',
                'next': self._reopen(),
            },
        }

    def action_refresh(self):
        self.ensure_one()
        return self._reopen()
