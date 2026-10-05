DEFAULT_MODELS = [
    "res.partner",
    "product.template",
    "sale.order",
    "account.move",
    "crm.lead",
    "project.task",
    "hr.employee",
]


def post_init_hook(env):
    """Create default config rows for the models that are installed."""
    Config = env["command.palette.search.model"].sudo()
    for seq, model in enumerate(DEFAULT_MODELS, start=1):
        if model not in env.registry:
            continue
        ir_model = env["ir.model"].sudo().search([("model", "=", model)], limit=1)
        if ir_model and not Config.with_context(active_test=False).search_count(
            [("model_id", "=", ir_model.id)]
        ):
            Config.create({"model_id": ir_model.id, "sequence": seq * 10})
