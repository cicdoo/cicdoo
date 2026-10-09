from unittest.mock import MagicMock, patch

import requests

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

REQ = 'odoo.addons.pos_elavon.models.elavon_request.requests'


def _resp(status=200, body=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body if body is not None else {}
    r.content = b'{}'
    r.reason = 'reason'
    return r


@tagged('post_install', '-at_install')
class TestElavon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # token refresh uses its own cursor: make it share the test transaction
        cls.registry_enter_test_mode_cls()
        cls.method = cls.env['pos.payment.method'].create({
            'name': 'Elavon',
            'use_payment_terminal': 'elavon',
            'elavon_client_id': 'cid',
            'elavon_client_secret': 'secret',
            'elavon_chain': 'TSTLA3',
            'elavon_location': 'SIMTEST',
            'elavon_terminal': 'RETERM1',
            'elavon_device_id': 'DEV0000000000001',
        })

    def _mock(self, mock_requests, message_body, token_calls=None):
        mock_requests.exceptions = requests.exceptions
        mock_requests.post.return_value = _resp(200, {'access_token': 'tok', 'expires_in': '899'})
        mock_requests.request.return_value = _resp(200, message_body)

    def _approved(self):
        return {'messageId': 'm1', 'message': {
            'identifiers': {'transId': 'T1'},
            'card': {'maskedPAN': 'XXXXXXXXXXXX4111', 'cardType': 'MC'},
            'compliance': {'credentialOnFile': {'returnComplianceData': 'RCD'}},
            'response': {'responseCode': '0000', 'responseText': 'COMPLETE', 'authorizationCode': 'A1'},
        }}

    def test_terminal_selection(self):
        keys = [k for k, _v in self.env['pos.payment.method']._get_payment_terminal_selection()]
        self.assertIn('elavon', keys)

    def test_constraints(self):
        for vals in ({'elavon_chain': 'TOOLONG'}, {'elavon_terminal': '123456789'},
                     {'elavon_location': ''}, {'elavon_client_secret': False}):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.method.write(vals)

    def test_reference_sequence(self):
        ref = self.env['pos.payment.method']._elavon_next_reference()
        self.assertEqual(len(ref), 8)
        self.assertTrue(ref.isdigit())
        self.assertNotEqual(ref, self.env['pos.payment.method']._elavon_next_reference())

    @patch(REQ)
    def test_sale_payload_and_token_cache(self, mock_requests):
        self._mock(mock_requests, self._approved())
        res = self.method.elavon_send_payment({'amount': 12.5, 'reference': '00000001', 'cashier': 'Bob'})
        self.method.elavon_send_payment({'amount': 3, 'reference': '00000002'})
        self.assertEqual(mock_requests.post.call_count, 1, "token must be cached")
        self.assertTrue(res['approved'])
        self.assertEqual(res['returnComplianceData'], 'RCD')
        args, kwargs = mock_requests.request.call_args_list[0]
        self.assertTrue(args[1].endswith('/devices/DEV0000000000001/message'))
        self.assertIn('uat.pos.hpi.elavonaws.com', args[1])
        self.assertEqual(kwargs['headers']['Accept-Version'], 'V2')
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer tok')
        envelope = kwargs['json']
        self.assertEqual(envelope['responseChannelType'], 'SYNCHRONOUS')
        message = envelope['message']
        self.assertEqual(message['transType'], 'SALE')
        self.assertEqual(message['transAmount'], '12.50')
        self.assertEqual(message['referenceNumber'], '00000001')
        self.assertEqual(message['identifiers'], {'chain': 'TSTLA3', 'location': 'SIMTEST', 'terminal': 'RETERM1'})
        self.assertEqual(message['partialAuthFlag'], '0')
        self.assertEqual(message['cashierId'], 'Bob')

    @patch(REQ)
    def test_refund_payload(self, mock_requests):
        self._mock(mock_requests, self._approved())
        self.method.elavon_send_payment({'amount': -5, 'reference': '00000003', 'returnComplianceData': 'RCD'})
        message = mock_requests.request.call_args.kwargs['json']['message']
        self.assertEqual(message['transType'], 'REFUND')
        self.assertEqual(message['transAmount'], '5.00')
        self.assertEqual(message['compliance']['credentialOnFile']['returnComplianceData'], 'RCD')

    @patch(REQ)
    def test_declined_at_http_200(self, mock_requests):
        body = {'message': {'response': {'responseCode': '0005', 'responseText': 'DECLINED'}}}
        self._mock(mock_requests, body)
        res = self.method.elavon_send_payment({'amount': 1, 'reference': '00000004'})
        self.assertFalse(res['approved'])
        self.assertEqual(res['responseText'], 'DECLINED')

    @patch(REQ)
    def test_error_shapes(self, mock_requests):
        self._mock(mock_requests, {})
        mock_requests.request.return_value = _resp(400, {'code': '400.0809.0027', 'message': 'Busy'})
        res = self.method.elavon_send_payment({'amount': 1, 'reference': '00000005'})
        self.assertIn('busy', res['error'])
        mock_requests.request.return_value = _resp(400, {'errors': {
            'code': '400.0809.0026', 'message': 'x', 'details': [{'attributeName': 'device-id', 'reason': 'nf'}]}})
        res = self.method.elavon_send_payment({'amount': 1, 'reference': '00000005'})
        self.assertIn('disconnected', res['error'])
        self.assertIn('device-id: nf', res['error'])
        self.assertNotIn('timeout', res)

    @patch(REQ)
    def test_timeout_flags_unknown_outcome(self, mock_requests):
        self._mock(mock_requests, {})
        mock_requests.request.return_value = _resp(504, {})
        res = self.method.elavon_send_payment({'amount': 1, 'reference': '00000006'})
        self.assertTrue(res['timeout'])
        mock_requests.request.side_effect = requests.exceptions.ReadTimeout()
        res = self.method.elavon_send_payment({'amount': 1, 'reference': '00000006'})
        self.assertTrue(res['timeout'])

    @patch(REQ)
    def test_inquiry(self, mock_requests):
        self._mock(mock_requests, self._approved())
        res = self.method.elavon_inquiry({'amount': 1, 'reference': '00000007'})
        self.assertTrue(res['found'])
        args, kwargs = mock_requests.request.call_args
        self.assertTrue(args[1].endswith('/gateways/message'))
        self.assertEqual(kwargs['json']['responseChannel']['responsePayloadFormat'], 'GATEWAYMESSAGE')
        self.assertEqual(kwargs['json']['message']['transType'], 'INQUIRY')
        mock_requests.request.return_value = _resp(200, {'message': {'response': {
            'responseCode': '0001', 'responseText': 'NO RECORD FOUND'}}})
        res = self.method.elavon_recover({'amount': 1, 'reference': '00000007'})
        self.assertFalse(res['found'])

    @patch(REQ)
    def test_pair_wizard(self, mock_requests):
        self._mock(mock_requests, {'deviceIdentifiers': {'deviceId': 'NEWDEVICE0000001'}})
        wizard = self.env['elavon.pair.wizard'].create({
            'payment_method_id': self.method.id, 'pairing_code': 'ABC123',
            'device_friendly_name': 'Front desk 1 long name'[:12]})
        wizard.action_pair()
        self.assertEqual(self.method.elavon_device_id, 'NEWDEVICE0000001')
        payload = mock_requests.request.call_args.kwargs['json']
        self.assertEqual(payload['pairingCode'], 'ABC123')
        self.assertLessEqual(len(payload['deviceFriendlyName']), 12)
        bad = self.env['elavon.pair.wizard'].create({'payment_method_id': self.method.id, 'pairing_code': 'x'})
        with self.assertRaises(UserError):
            bad.action_pair()

    def test_settings_row_and_shortcut(self):
        view = self.env['res.config.settings'].get_view(
            self.env.ref('point_of_sale.res_config_settings_view_form').id)
        self.assertIn('pos_elavon_setting', view['arch'])
        action = self.env['res.config.settings'].with_context(
            selection='elavon', provider_name='Elavon').open_payment_method_form()
        self.assertEqual(action['context']['default_use_payment_terminal'], 'elavon')
        self.assertEqual(action['context']['default_payment_method_type'], 'terminal')
