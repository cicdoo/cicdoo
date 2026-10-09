import logging
import uuid
from datetime import timedelta

import requests

from odoo import _, fields
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

HOSTS = {
    True: 'https://uat.pos.hpi.elavonaws.com',
    False: 'https://devices.elavongateway.com',
}
MESSAGE_TYPE = 'application/vnd.elavon.transaction-b.v1+json'
TOKEN_MARGIN = timedelta(seconds=60)
DEFAULT_TIMEOUT = 120  # POS > CPI (115 s) per the CPI timeout cascade

KNOWN_ERRORS = {
    '400.0809.0026': "The Elavon device is not found or disconnected.",
    '400.0809.0027': "The Elavon device is busy with another transaction. Try again shortly.",
}
KNOWN_STATUS = {
    408: "The Elavon transaction timed out.",
    504: "Elavon gateway timed out.",
    417: "Elavon could not reach the device to apply the change.",
}


class ElavonError(UserError):
    def __init__(self, message, http_status=None, code=None):
        super().__init__(message)
        self.http_status = http_status
        self.code = code


class ElavonTimeout(ElavonError):
    """The outcome of the request is unknown (timeout, 408, 504, network loss)."""


def parse_error(response):
    """Build a readable ElavonError from a CPI error response.

    CPI returns two shapes: ``{"code", "message", "details": [{"errorDetail": {...}}]}``
    and ``{"errors": {"code", "message", "details": [{...}]}}``.
    """
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    err = body.get('errors') if isinstance(body.get('errors'), dict) else body
    code = err.get('code')
    message = err.get('message') or response.reason or ''
    details = []
    for detail in err.get('details') or []:
        if not isinstance(detail, dict):
            continue
        detail = detail.get('errorDetail') or detail
        reason = detail.get('reason') or detail.get('message')
        if reason:
            attr = detail.get('attributeName')
            details.append(f"{attr}: {reason}" if attr else reason)
    status = response.status_code
    text = KNOWN_ERRORS.get(code) or KNOWN_STATUS.get(status)
    text = _(text) if text else _("Elavon error %(status)s: %(message)s", status=status, message=message)
    if details:
        text += " (%s)" % "; ".join(details)
    if code:
        text += " [%s]" % code
    cls = ElavonTimeout if status in (408, 504) else ElavonError
    return cls(text, http_status=status, code=code)


class ElavonClient:
    """Small CPI client bound to one payment method."""

    def __init__(self, payment_method):
        self.method = payment_method.sudo()

    @property
    def base_url(self):
        return HOSTS[bool(self.method.elavon_test_mode)]

    def _headers(self, token=None, content_type='application/json'):
        headers = {
            'Accept': 'application/json',
            'Accept-Version': 'V2',
            'Correlation-Id': uuid.uuid4().hex,
        }
        if content_type:
            headers['Content-Type'] = content_type
        if token:
            headers['Authorization'] = 'Bearer %s' % token
        return headers

    def get_token(self, force=False):
        """Return a cached bearer token, requesting a new one only when needed.

        Frequent token requests get the IP blocked by Elavon, so the token is
        shared through the database. The refresh runs in its own cursor with a
        row lock so that a long card transaction never holds the lock and
        concurrent workers do not request tokens simultaneously.
        """
        method = self.method
        method.ensure_one()
        with method.pool.cursor() as cr:
            cr.execute("""
                SELECT elavon_client_id, elavon_client_secret, elavon_token, elavon_token_expiry
                  FROM pos_payment_method WHERE id = %s FOR UPDATE
            """, [method.id])
            row = cr.fetchone()
            if not row:
                raise ElavonError(_("The payment method no longer exists."))
            client_id, secret, token, expiry = row
            now = fields.Datetime.now()
            if not force and token and expiry and expiry - TOKEN_MARGIN > now:
                return token
            if not client_id or not secret:
                raise ElavonError(_("Elavon client ID and secret are not configured."))
            try:
                response = requests.post(
                    f'{self.base_url}/credentials/token',
                    data={'grant_type': 'client_credentials'},
                    auth=(client_id, secret),
                    headers=self._headers(content_type=None),
                    timeout=30,
                )
            except requests.exceptions.RequestException as e:
                _logger.warning("Elavon token request failed: %s", e)
                raise ElavonError(_("Could not reach Elavon to get an access token."))
            if response.status_code != 200:
                raise parse_error(response)
            body = response.json()
            token = body.get('access_token')
            if not token:
                raise ElavonError(_("Elavon did not return an access token."))
            try:
                expires_in = int(body.get('expires_in') or 899)
            except (TypeError, ValueError):
                expires_in = 899
            cr.execute("""
                UPDATE pos_payment_method SET elavon_token = %s, elavon_token_expiry = %s WHERE id = %s
            """, [token, now + timedelta(seconds=expires_in), method.id])
            return token

    def request(self, http_method, path, payload=None, timeout=DEFAULT_TIMEOUT, content_type='application/json'):
        for attempt in (0, 1):
            token = self.get_token(force=bool(attempt))
            try:
                response = requests.request(
                    http_method, f'{self.base_url}{path}', json=payload,
                    headers=self._headers(token, content_type), timeout=timeout,
                )
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
                _logger.warning("Elavon request %s failed: %s", path, e)
                raise ElavonTimeout(_("No answer from Elavon (%s).", type(e).__name__))
            except requests.exceptions.RequestException as e:
                raise ElavonError(_("Elavon request failed: %s", e))
            if response.status_code == 401 and not attempt:
                continue  # expired/revoked token: refresh once
            break
        if response.status_code >= 400:
            raise parse_error(response)
        try:
            return response.json() if response.content else {}
        except ValueError:
            raise ElavonError(_("Elavon returned an invalid response."))

    def post_message(self, message, gateway=False, message_id=None, timeout=DEFAULT_TIMEOUT):
        """Send a transaction/device message and return the response body."""
        envelope = {
            'responseChannelType': 'SYNCHRONOUS',
            'responseChannel': {'responsePayloadFormat': 'GATEWAYMESSAGE' if gateway else 'DEVICEMESSAGE'},
            'messageId': message_id or uuid.uuid4().hex[:16],
            'messageType': MESSAGE_TYPE,
            'message': message,
        }
        if gateway:
            path = '/gateways/message'
        else:
            if not self.method.elavon_device_id:
                raise ElavonError(_("No Elavon device is paired with this payment method."))
            path = f'/devices/{self.method.elavon_device_id}/message'
        return self.request('POST', path, envelope, timeout=timeout, content_type=MESSAGE_TYPE)

    def pair_device(self, pairing_code, friendly_name):
        method = self.method
        payload = {
            'pairingCode': pairing_code,
            'deviceFriendlyName': friendly_name[:12],
            'location': method.elavon_location,
            'metaData': [
                {'key': 'CHAIN', 'value': method.elavon_chain},
                {'key': 'LOCATION', 'value': method.elavon_location},
                {'key': 'TERMINAL', 'value': method.elavon_terminal},
            ],
        }
        return self.request('POST', '/devices', payload, timeout=30)
