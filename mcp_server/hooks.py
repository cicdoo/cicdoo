# Seed convenience mcp.model.access rows for commonly-wanted standard models,
# skipping any whose app isn't installed. Not a static data file because this
# module only depends on 'base' and must not hard-require sale/crm/etc.

SEED_MODELS = [
    'res.partner',
    'crm.lead',
    'sale.order',
    'project.task',
    'product.template',
    'account.move',
    'stock.picking',
    'hr.employee',
    'calendar.event',
]


def post_init_seed_model_access(env):
    Access = env['mcp.model.access'].sudo()
    already_seeded = set(Access.search([]).mapped('model_name'))
    for model_name in SEED_MODELS:
        if model_name in already_seeded:
            continue
        model = env['ir.model'].sudo().search([('model', '=', model_name)], limit=1)
        if model:
            Access.create({'model_id': model.id})
