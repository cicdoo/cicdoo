import base64
import binascii
import hashlib
import logging
from functools import cache

from odoo import api, models
from odoo.tools.misc import file_open

_logger = logging.getLogger(__name__)

# What ir_binary serves when a binary field is empty. Core hands it out with
# HTTP 200 from a local path, which is what lets the editor read it back and
# persist it over the image it failed to load.
_PLACEHOLDER_PATH = 'web/static/img/placeholder.png'


@cache
def _placeholder_sha1():
    """sha1 of core's placeholder image, or None if it cannot be read."""
    try:
        with file_open(_PLACEHOLDER_PATH, 'rb') as f:
            return hashlib.sha1(f.read()).hexdigest()
    except Exception:  # noqa: BLE001 - a missing placeholder must not break saves
        _logger.warning("Could not read %s to guard against it", _PLACEHOLDER_PATH)
        return None


class IrQwebFieldImage(models.AbstractModel):
    _inherit = 'ir.qweb.field.image'

    def load_remote_url(self, url):
        """Resolve one of our own public/CDN URLs back to its attachment.

        Core identifies an editor image by the *path* of its URL:
        ``from_html()`` only takes the ORM branch when the path starts with
        ``/web/image``, and the client side matches on ``URL.pathname`` the same
        way. A ``public_url``/CDN URL matches neither, so the save falls through
        to here, which re-downloads the bytes and pipes them through Pillow.

        Pillow cannot read SVG. It returns None, ``save_embedded_field()`` skips
        the write, the field is left empty, and ``ir_binary`` then serves
        ``web/static/img/placeholder.png`` with HTTP 200 -- which, being
        same-origin, the editor *can* read back and persist. The uploaded logo
        is replaced by the placeholder, and the replacement is uploaded to the
        bucket as if it were the user's own content. Every retry reproduces it.

        Looking the attachment up instead keeps the CDN and introduces no new
        ingestion path: the bytes are already in the filestore and already
        passed ``_check_contents()`` when they were first uploaded. The keys are
        content-addressed, so the lookup is exact. This covers all three
        ``load_remote_url`` call sites, including the ``-redirect`` branch of
        ``from_html()``.
        """
        attachment = self.env['ir.attachment']._find_by_s3_public_url(url)
        if not attachment:
            return super().load_remote_url(url)

        data = attachment.raw
        if not data:
            # The row exists but holds nothing. Re-downloading would walk
            # straight back into the placeholder loop, so refuse instead:
            # returning None makes save_embedded_field() skip the write and
            # leave whatever the field already holds.
            _logger.error(
                "Refusing to resolve %r: attachment %s carries no payload, so saving it "
                "would blank the field", url, attachment.id)
            return None
        return base64.b64encode(data)

    @api.model
    def from_html(self, model, field, element):
        """Refuse to persist Odoo's own placeholder image.

        A last-resort guard, not the fix -- ``load_remote_url()`` above is what
        stops the placeholder being reached in the first place. But an editor
        save that reads back a placeholder means the real image could not be
        loaded, and writing it is silent, self-propagating corruption: the
        placeholder lands in the field, is uploaded to the bucket under its own
        content-addressed key, and nothing in the object or its metadata says it
        is not the user's content. Failing the save loudly is strictly better.

        Scoped to the editor save path on purpose. ``ir.attachment.write`` is
        left alone: core legitimately serves that PNG, and
        ``/html_editor/modify_image`` can legitimately store it.
        """
        value = super().from_html(model, field, element)
        if not value:
            return value

        expected = _placeholder_sha1()
        if not expected:
            return value
        # Core's from_html() does not consistently base64-encode: the local/
        # remote-image branches (relevant here, since the placeholder is always
        # reached via the local-static-file branch) return raw bytes, while an
        # existing attachment-backed field returns whatever BinaryValue it
        # already holds. Handle whichever shape shows up instead of assuming
        # base64.
        if isinstance(value, str):
            try:
                payload = base64.b64decode(value)
            except (binascii.Error, TypeError, ValueError):
                return value
        else:
            try:
                payload = bytes(value)
            except TypeError:
                return value
        if hashlib.sha1(payload).hexdigest() != expected:
            return value

        _logger.error(
            "Refusing to save Odoo's placeholder image over %s.%s: the editor read back a "
            "placeholder, which means the real image could not be loaded. Leaving the "
            "existing value in place.",
            getattr(model, '_name', model), getattr(field, 'name', field))
        return None
