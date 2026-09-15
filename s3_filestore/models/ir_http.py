import logging

from odoo import api, models
from odoo.http import request

from .ir_attachment import S3_MARKER, S3_PRESIGNED_MAX_AGE

_logger = logging.getLogger(__name__)

# S3/R2 presigned GET query strings carry one of these. Used to tell a
# presigned redirect (must not be cached long, must not be cached shared --
# the signature is effectively a bearer token) apart from a plain public/CDN
# redirect (safe to cache long and shared) without needing a side channel
# between _binary_ir_attachment_redirect_content() and _response_by_status():
# core's (status, headers, content) tuple drops `headers` entirely for a
# redirect, so the signal has to be recoverable from `content` (the URL)
# alone.
_S3_SIGNATURE_MARKERS = ('X-Amz-Signature=', 'Signature=')


def _is_presigned_s3_url(url):
    return any(marker in url for marker in _S3_SIGNATURE_MARKERS)


class IrHttp(models.AbstractModel):
    """S3 redirect/serving layer.

    19.0 serves S3-backed attachments by returning an odoo.http.Stream that
    can redirect straight to the bucket/CDN, bypassing Odoo entirely
    (ir.attachment._to_http_stream(), backed by odoo.http.Stream and
    ir.binary, neither of which exist on this version). 15.0's binary-serving
    pipeline (ir_http.binary_content() -> _binary_ir_attachment_redirect_content()
    -> _response_by_status()) has no Stream abstraction, but it already has a
    redirect primitive: _binary_ir_attachment_redirect_content() can return a
    status/content pair that _response_by_status() turns into a redirect
    response. This reproduces the 19.0 behaviour (redirect to S3/CDN for plain
    downloads, force real bytes through Odoo when a resize is requested, short
    cache lifetime on presigned URLs) on top of that primitive, using a new
    status code (302) so the existing 301 handling (module-relative
    ir.attachment.url redirects) is untouched.
    """
    _inherit = 'ir.http'

    @classmethod
    def _binary_ir_attachment_redirect_content(cls, record, default_mimetype='application/octet-stream'):
        if (
            record._name == 'ir.attachment'
            and record.type == 'binary'
            and record.store_fname
            and record.store_fname.startswith(S3_MARKER)
            and not record.env.context.get('s3_filestore_force_local')
        ):
            url = record._get_s3_redirect_url()
            if url:
                filehash = '"%s"' % record.checksum if record.checksum else None
                mimetype = record.mimetype or default_mimetype
                return 302, url, record.name, mimetype, filehash
        return super()._binary_ir_attachment_redirect_content(record, default_mimetype=default_mimetype)

    def _response_by_status(self, status, headers, content):
        if status == 302:
            response = request.redirect(content, code=302, local=False)
            if _is_presigned_s3_url(content):
                # A presigned URL's own signature already expires in
                # S3_PRESIGNED_EXPIRES_IN seconds; nothing with access to it
                # is meant to be able to replay it past that, and a shared
                # cache storing it would let it do exactly that.
                response.cache_control.max_age = S3_PRESIGNED_MAX_AGE
                response.cache_control.private = True
            else:
                response.cache_control.max_age = self.env['ir.attachment']._get_s3_redirect_max_age()
                response.cache_control.public = True
            return response
        return super()._response_by_status(status, headers, content)

    @api.model
    def _content_image(self, xmlid=None, model='ir.attachment', res_id=None, field='datas',
            filename_field='name', unique=None, filename=None, mimetype=None, download=None,
            width=0, height=0, crop=False, quality=0, access_token=None, **kwargs):
        if width or height or crop:
            # A resize was explicitly requested (mirrors core's own resize
            # gate: quality alone never triggers image_process(), so it is
            # deliberately excluded here too). binary_content() would
            # otherwise ask ir.attachment for a redirect and core cannot
            # resize a URL -- the client would get the full-size original
            # with no crop/resize applied. Force the S3 branch to read real
            # bytes through _file_read() instead so image_process() below
            # runs on actual pixels, mirroring 19.0's ir.binary override
            # (_s3_resize_requested / _get_image_stream_from).
            self = self.with_context(s3_filestore_force_local=True)
        return super()._content_image(
            xmlid=xmlid, model=model, res_id=res_id, field=field, filename_field=filename_field,
            unique=unique, filename=filename, mimetype=mimetype, download=download,
            width=width, height=height, crop=crop, quality=quality, access_token=access_token,
            **kwargs)

    @api.model
    def _content_image_get_response(self, status, headers, image_base64, model='ir.attachment',
            field='datas', download=None, width=0, height=0, crop=False, quality=0):
        if status == 302:
            # _content_image() above guarantees a resize was not requested
            # whenever status is 302 (it forces local bytes -- status 200 --
            # otherwise), so `image_base64` here is actually the redirect URL,
            # not image data: it must not be handed to image_process().
            return self._response_by_status(status, headers, image_base64)
        return super()._content_image_get_response(
            status, headers, image_base64, model=model, field=field, download=download,
            width=width, height=height, crop=crop, quality=quality)
