from odoo import models
from odoo.addons.base.models.res_users import INDEX_SIZE, KEY_CRYPT_CONTEXT


class ResUsersApikeys(models.Model):
    _inherit = 'res.users.apikeys'

    def _generate_mcp_key(self, name, expiration_date):
        """Generate a key scoped to 'mcp' only: it authenticates against the
        /mcp endpoint and nowhere else, unlike a scope-less key which grants
        full RPC access."""
        return self._generate('mcp', name, expiration_date)

    def _check_credentials_mcp(self, key):
        """Like _check_credentials(scope='mcp', key=key), but also returns
        the matched row id so callers can rate-limit and audit-log per key."""
        index = key[:INDEX_SIZE]
        self.env.cr.execute('''
            SELECT k.id, k.user_id, k.key
            FROM {table} k
            INNER JOIN res_users u ON u.id = k.user_id
            WHERE u.active AND k.index = %s AND k.scope = 'mcp'
              AND (k.expiration_date IS NULL OR k.expiration_date >= now() at time zone 'utc')
        '''.format(table=self._table), [index])
        for apikey_id, user_id, current_key in self.env.cr.fetchall():
            if KEY_CRYPT_CONTEXT.verify(key, current_key):
                return apikey_id, user_id
        return None, None
