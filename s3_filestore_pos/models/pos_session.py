from odoo import models


class PosSession(models.Model):
    _inherit = 'pos.session'

    def load_data(self, models_to_load, only_data=False):
        # The POS client only tests `image_128` for truthiness before building a
        # /web/image URL, so the session payload never needs the real bytes. The
        # flag is read by product.product._read_format, and covers the product
        # reads added by pos_loyalty, pos_discount and pos_blackbox_be too, since
        # they all run inside this call with this env.
        return super(
            PosSession, self.with_context(pos_image_existence_only=True)
        ).load_data(models_to_load, only_data)
