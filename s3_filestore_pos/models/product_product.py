from odoo import models

IMAGE_FIELD = 'image_128'


class ProductProduct(models.Model):
    _inherit = 'product.product'

    def _read_format(self, fnames, load='_classic_read'):
        if not self.env.context.get('pos_image_existence_only') or IMAGE_FIELD not in fnames:
            return super()._read_format(fnames, load=load)

        # image_128 is a non-stored compute with no @api.depends, so leaving it out
        # of fnames means fetch()/search_fetch() ignore it and _compute_image_128
        # never runs: the filestore is not read at all.
        rows = super()._read_format([f for f in fnames if f != IMAGE_FIELD], load=load)
        has_image = self._pos_has_image_128()
        for row in rows:
            row[IMAGE_FIELD] = has_image.get(row['id'], False)
        return rows

    def _pos_has_image_128(self):
        """Mirror _compute_image_128 (variant image, else template image) using only
        ir_attachment.file_size, which bin_size=True reads straight off the column.

        Both fields read here are stored attachment fields, so Binary.read honours
        bin_size and returns a human-readable size instead of the content. That is
        falsy exactly when the content is missing or empty, so bool() of it matches
        bool() of the real bytes.
        """
        sized = self.with_context(bin_size=True)
        tmpl_has_image = {tmpl.id: bool(tmpl.image_128) for tmpl in sized.product_tmpl_id}
        return {
            product.id: bool(product.image_variant_128)
            or tmpl_has_image.get(product.product_tmpl_id.id, False)
            for product in sized
        }
