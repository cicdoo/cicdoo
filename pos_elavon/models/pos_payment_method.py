from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .elavon_request import ElavonClient, ElavonError, ElavonTimeout

MANAGER_GROUP = 'point_of_sale.group_pos_manager'


class PosPaymentMethod(models.Model):
    _inherit = 'pos.payment.method'

    elavon_client_id = fields.Char(string="Elavon Client ID", copy=False, groups=MANAGER_GROUP,
        help="Integrator client ID issued by Elavon (websales@elavon.com).")
    elavon_client_secret = fields.Char(string="Elavon Client Secret", copy=False, groups=MANAGER_GROUP)
    elavon_test_mode = fields.Boolean(string="Elavon Test Mode", default=True,
        help="Use the Elavon UAT environment instead of production.")
    elavon_chain = fields.Char(string="Elavon Chain", copy=False, help="Chain code (1-6 characters).")
    elavon_location = fields.Char(string="Elavon Location", copy=False, help="Location name (1-16 characters).")
    elavon_terminal = fields.Char(string="Elavon Terminal", copy=False, help="Terminal ID (1-8 characters).")
    elavon_device_id = fields.Char(string="Elavon Device ID", copy=False,
        help="Device ID returned by Elavon when the PIN pad is paired.")
    elavon_device_name = fields.Char(string="Elavon Device Name", copy=False)
    elavon_token = fields.Char(copy=False, groups=MANAGER_GROUP)
    elavon_token_expiry = fields.Datetime(copy=False, groups=MANAGER_GROUP)

    def _get_payment_terminal_selection(self):
        return super()._get_payment_terminal_selection() + [('elavon', 'Elavon')]

    @api.constrains('use_payment_terminal', 'elavon_client_id', 'elavon_client_secret',
                    'elavon_chain', 'elavon_location', 'elavon_terminal')
    def _check_elavon_configuration(self):
        limits = {'elavon_chain': 6, 'elavon_location': 16, 'elavon_terminal': 8}
        for method in self.sudo().filtered(lambda m: m.use_payment_terminal == 'elavon'):
            if not (method.elavon_client_id and method.elavon_client_secret):
                raise ValidationError(_("The Elavon client ID and secret are required."))
            for fname, limit in limits.items():
                value = method[fname]
                if not value or len(value) > limit:
                    raise ValidationError(_(
                        "%(field)s is required and must have 1 to %(limit)s characters.",
                        field=method._fields[fname]._description_string(self.env), limit=limit,
                    ))

    # ------------------------------------------------------------------
    # Form actions
    # ------------------------------------------------------------------
    def action_elavon_pair_device(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Pair Elavon device"),
            'res_model': 'elavon.pair.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_payment_method_id': self.id},
        }

    def action_elavon_healthcheck(self):
        self.ensure_one()
        client = ElavonClient(self)
        try:
            body = client.post_message(
                self._elavon_message('HEALTHCHECK', self._elavon_next_reference()), timeout=30)
        except ElavonError as e:
            raise UserError(str(e))
        response = (body.get('message') or {}).get('response') or {}
        ok = response.get('responseCode') == '0000'
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _("Elavon healthcheck"),
                'message': _("Device status: %s", response.get('responseText') or _("unknown")),
                'type': 'success' if ok else 'warning',
                'sticky': False,
            },
        }

    # ------------------------------------------------------------------
    # Message building
    # ------------------------------------------------------------------
    @api.model
    def _elavon_next_reference(self):
        """8-digit reference, unique per database and therefore within any open batch."""
        return self.env['ir.sequence'].sudo().next_by_code('elavon.reference')

    def _elavon_message(self, trans_type, reference, amount=None, cashier=None):
        self.ensure_one()
        method = self.sudo()
        message = {
            'transType': trans_type,
            'referenceNumber': reference,
            'identifiers': {
                'chain': method.elavon_chain,
                'location': method.elavon_location,
                'terminal': method.elavon_terminal,
            },
            'transactionDateTime': fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'cashierId': (cashier or self.env.user.name or '')[:50],
        }
        if amount is not None:
            message['transAmount'] = amount
        return message

    def _elavon_format_amount(self, amount):
        currency = self.sudo().company_id.currency_id
        return '%.2f' % abs(currency.round(amount))

    @api.model
    def _elavon_normalize(self, body):
        """Flatten a CPI response body into what the POS needs."""
        message = body.get('message') or {}
        response = message.get('response') or {}
        card = message.get('card') or {}
        identifiers = message.get('identifiers') or {}
        cof = (message.get('compliance') or {}).get('credentialOnFile') or {}
        emv = message.get('EMV') or message.get('emv') or {}
        code = response.get('responseCode')
        text = response.get('responseText') or response.get('hostResponseText') or ''
        return {
            'approved': code == '0000',
            'responseCode': code,
            'responseText': text,
            'authorizationCode': response.get('authorizationCode'),
            'transId': identifiers.get('transId'),
            'messageId': body.get('messageId'),
            'cardBrand': card.get('brand') or card.get('cardType'),
            'cardType': card.get('cardType'),
            'maskedPan': card.get('maskedPAN'),
            'cardholderName': card.get('cardholderName'),
            'receipt': {
                'applicationLabel': emv.get('iccApplicationLabel') if isinstance(emv, dict) else None,
                'hostResponseText': response.get('hostResponseText'),
                'batchNumber': response.get('batchNumber'),
                'authorizedDateTime': response.get('authorizedDateTime'),
            },
            'returnComplianceData': cof.get('returnComplianceData'),
        }

    # ------------------------------------------------------------------
    # RPC called by the POS (secrets never leave the server)
    # ------------------------------------------------------------------
    @api.model
    def _elavon_check_pos_method(self, method):
        method.ensure_one()
        if method.use_payment_terminal != 'elavon':
            raise UserError(_("This payment method is not an Elavon terminal."))

    def elavon_get_reference(self):
        self.ensure_one()
        self._elavon_check_pos_method(self)
        return self._elavon_next_reference()

    def elavon_send_payment(self, data):
        """SALE (amount > 0) or REFUND (amount < 0), synchronous.

        :param dict data: ``amount``, ``reference`` and optionally ``cashier``
            and ``returnComplianceData`` (refunds).
        :return: normalized dict, ``{'error': str}`` or ``{'timeout': True, 'error': str}``
            when the outcome is unknown and the caller must run :meth:`elavon_recover`.
        """
        self.ensure_one()
        self._elavon_check_pos_method(self)
        amount = float(data['amount'])
        is_refund = amount < 0
        message = self._elavon_message(
            'REFUND' if is_refund else 'SALE', data['reference'],
            self._elavon_format_amount(amount), data.get('cashier'))
        message['currency'] = {'merchantCurrencyCode': self.sudo().company_id.currency_id.name}
        message['partialAuthFlag'] = '0'
        if is_refund and data.get('returnComplianceData'):
            message['compliance'] = {'credentialOnFile': {'returnComplianceData': data['returnComplianceData']}}
        try:
            body = ElavonClient(self).post_message(message)
        except ElavonTimeout as e:
            return {'timeout': True, 'error': str(e)}
        except ElavonError as e:
            return {'error': str(e)}
        return self._elavon_normalize(body)

    def elavon_cancel(self, data):
        """CANCEL: send the PIN pad back to its home screen."""
        self.ensure_one()
        self._elavon_check_pos_method(self)
        message = self._elavon_message('CANCEL', data['reference'], cashier=data.get('cashier'))
        try:
            body = ElavonClient(self).post_message(message, timeout=30)
        except ElavonError as e:
            return {'error': str(e)}
        return self._elavon_normalize(body)

    def elavon_inquiry(self, data):
        """INQUIRY: was the transaction processed? Same reference, amount and identifiers."""
        self.ensure_one()
        self._elavon_check_pos_method(self)
        message = self._elavon_message(
            'INQUIRY', data['reference'], self._elavon_format_amount(float(data['amount'])), data.get('cashier'))
        try:
            body = ElavonClient(self).post_message(message, gateway=True, timeout=60)
        except ElavonError as e:
            return {'error': str(e)}
        result = self._elavon_normalize(body)
        text = (result.get('responseText') or '').upper()
        result['found'] = 'NO RECORD FOUND' not in text and bool(result.get('transId') or result['approved'])
        return result

    def elavon_recover(self, data):
        """Timeout recovery: CANCEL, then INQUIRY.

        :return: inquiry result with ``found``; ``{'error': str}`` when the
            outcome could not be determined (do not retry automatically).
        """
        self.ensure_one()
        self.elavon_cancel(data)  # best effort, the device may already be idle
        return self.elavon_inquiry(data)
