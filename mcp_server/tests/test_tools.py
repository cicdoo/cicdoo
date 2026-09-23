from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged

from ..mcp import tools


@tagged('post_install', '-at_install')
class TestMcpTools(TransactionCase):

    def _access(self, model, **vals):
        return self.env['mcp.model.access'].create({
            'model_id': self.env['ir.model']._get(model).id,
            **vals,
        })

    def test_call_method_denylisted_rejected(self):
        # The deny-list is checked before the allow-list, so 'write' is
        # rejected through odoo_call_method regardless of configuration.
        access = self._access('res.partner', allow_call_method=True)
        partner = self.env['res.partner'].create({'name': "Test Partner"})
        result = tools.handle_tools_call(self.env, {
            'name': 'odoo_call_method',
            'arguments': {'model': 'res.partner', 'method': 'write', 'ids': [partner.id],
                           'kwargs': {'vals': {'name': "Hacked"}}},
        }, {})
        self.assertTrue(result.get('isError'))
        # The model layer also refuses to let an admin allow-list a
        # deny-listed name in the first place (defense in depth).
        with self.assertRaises(ValidationError):
            self.env['mcp.access.method'].create({
                'access_id': access.id, 'method_name': 'write',
            })

    def test_call_method_requires_allowlist(self):
        self._access('res.partner', allow_call_method=True)
        partner = self.env['res.partner'].create({'name': "Test Partner"})
        result = tools.handle_tools_call(self.env, {
            'name': 'odoo_call_method',
            'arguments': {'model': 'res.partner', 'method': 'action_archive', 'ids': [partner.id]},
        }, {})
        self.assertTrue(result.get('isError'))

    def test_call_method_success(self):
        access = self._access('res.partner', allow_call_method=True)
        access.write({'method_ids': [(0, 0, {'method_name': 'action_archive'})]})
        partner = self.env['res.partner'].create({'name': "Test Partner"})
        result = tools.handle_tools_call(self.env, {
            'name': 'odoo_call_method',
            'arguments': {'model': 'res.partner', 'method': 'action_archive', 'ids': [partner.id]},
        }, {})
        self.assertFalse(result.get('isError'), result)
        self.assertFalse(partner.active)

    def test_template_scopes_permission_to_group(self):
        outside_group = self.env['res.groups'].create({'name': "MCP Test Outside Group"})
        template = self.env['mcp.access.template'].create({
            'name': "Test Template",
            'group_ids': [(6, 0, [outside_group.id])],
        })
        self._access('res.partner', allow_write=True, template_id=template.id)

        self.assertFalse(tools._get_access(self.env, 'res.partner', flag='allow_write'))

        outside_group.users = [(4, self.env.uid)]
        self.env['mcp.model.access']._invalidate()
        self.assertTrue(tools._get_access(self.env, 'res.partner', flag='allow_write'))

    def test_existing_global_row_unaffected(self):
        self._access('res.partner', allow_search=True)
        self.assertTrue(tools._get_access(self.env, 'res.partner', flag='allow_search'))

    def test_one2many_command_create(self):
        self._access('res.partner', allow_create=True)
        result = tools._tool_odoo_create(self.env, {
            'model': 'res.partner',
            'values': {'name': "Parent Partner", 'child_ids': [[0, 0, {'name': "Kid"}]]},
        })
        partner_id = result['structuredContent']['id']
        partner = self.env['res.partner'].browse(partner_id)
        self.assertEqual(len(partner.child_ids), 1)
        self.assertEqual(partner.child_ids.name, "Kid")

    def test_fields_get_expand_relations(self):
        self._access('res.partner', allow_read=True, allow_search=True)
        result = tools._tool_odoo_fields_get(self.env, {'model': 'res.partner', 'expand_relations': True})
        fields_data = result['structuredContent']
        self.assertIn('relation_fields', fields_data['child_ids'])
        self.assertIn('relation_fields', fields_data['category_id'])
