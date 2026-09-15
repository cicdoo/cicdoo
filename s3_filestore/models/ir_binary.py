from odoo import api, models


class IrBinary(models.AbstractModel):
    _inherit = 'ir.binary'

    @api.model
    def _s3_resize_requested(self, width, height, crop, quality):
        """Whether the caller explicitly asked for processed image bytes.

        Deliberately mirrors core's own ``(width or height or crop)`` test
        rather than the broader "any non-default argument" reading:

        * ``quality`` alone never makes core call ``image_process()``, so
          honouring it here would download from S3 for nothing.
        * The check runs *before* core's ``image_guess_size_from_field_name()``
          fallback, so ``/web/image/res.users/2/avatar_128`` keeps redirecting.
          ``image.mixin`` already stores those fields at the right size, so the
          redirect serves identical pixels; forcing a local resize would push
          every backend avatar through an S3 GET plus Pillow for no gain.
        """
        return bool(width) or bool(height) or bool(crop)

    def _get_image_stream_from(
        self, record, field_name='raw', filename=None, filename_field='name',
        mimetype=None, default_mimetype='image/png', placeholder=None,
        width=0, height=0, crop=False, quality=0,
    ):
        if self._s3_resize_requested(width, height, crop, quality):
            # ir.attachment._to_http_stream() redirects S3-backed attachments to
            # the bucket, and core then bails out of resizing because it cannot
            # transform a url stream -- the client would get the full-size
            # original. Ask the attachment for the bytes instead so that core's
            # own image_process() path runs unchanged.
            #
            # The flag has to go on `self` as well as on `record`:
            # _record_to_stream() re-searches attachment-backed binary fields
            # through `self.env`, not through `record`, so setting it only on
            # `record` would silently miss every /web/image/<model>/<id>/<field>
            # request. It is scoped to these two recordsets on purpose; it must
            # not leak into the global request context.
            self = self.with_context(s3_filestore_force_local=True)
            record = record.with_context(s3_filestore_force_local=True)
        return super()._get_image_stream_from(
            record, field_name, filename, filename_field, mimetype,
            default_mimetype, placeholder, width, height, crop, quality,
        )
