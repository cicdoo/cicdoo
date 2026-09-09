from odoo import api, fields, models
from odoo.osv import expression


class S3FilestoreMigrateWizard(models.TransientModel):
    _name = 's3.filestore.migrate.wizard'
    _description = "S3 Filestore Migration Wizard"

    pending_count = fields.Integer(compute='_compute_pending_count')

    @api.depends()
    def _compute_pending_count(self):
        Attachment = self.env['ir.attachment']
        for wizard in self:
            if Attachment._storage() != 's3':
                wizard.pending_count = 0
                continue
            domain = expression.AND([
                Attachment._get_storage_domain(),
                ['&', ('type', '=', 'binary'), '|', ('res_field', '=', False), ('res_field', '!=', False)],
            ])
            wizard.pending_count = Attachment.search_count(domain)

    def action_migrate(self):
        self.env['ir.attachment'].sudo().force_storage()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': "S3 Filestore",
                'message': "Attachments have been synced to S3.",
                'type': 'success',
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
