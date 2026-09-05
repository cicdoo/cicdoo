import random

from odoo import fields, models

# A small, visually distinct, colorblind-tolerant palette (paired with the
# status icon overlays on the boards, colour is never the only signal).
BOARD_COLORS = [
    '#3B82F6', '#10B981', '#F59E0B', '#8B5CF6',
    '#EC4899', '#14B8A6', '#F97316', '#6366F1',
]


class BrekupaEngineerProfile(models.Model):
    _name = 'brekupa.engineer.profile'
    _description = 'Brekupa Engineer Board Profile'

    user_id = fields.Many2one('res.users', required=True, ondelete='cascade')
    board_color = fields.Char(required=True, default=lambda self: random.choice(BOARD_COLORS))

    _sql_constraints = [
        ('user_uniq', 'unique(user_id)', "This user already has an engineer board profile."),
    ]
