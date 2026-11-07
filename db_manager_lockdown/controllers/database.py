# -*- coding: utf-8 -*-
"""Refuse every database-manager route while list_db is off."""

import odoo.tools
from odoo.http import request, route
from werkzeug.exceptions import abort

from odoo.addons.web.controllers.database import Database as WebDatabase


class Database(WebDatabase):

    def _refuse_when_listing_disabled(self):
        """404 before the upstream method when database listing is disabled.

        Raising ``request.not_found()`` is enough for ``type='http'`` routes.
        ``/web/database/list`` is ``type='jsonrpc'``, and that dispatcher
        rewrites ``NotFound`` into a JSON-RPC body with HTTP 200. Aborting
        with the 404 response leaves ``HTTPException.code`` unset, so the
        server returns that response unchanged for every route here.
        """
        if odoo.tools.config['list_db']:
            return
        abort(request.not_found().get_response())

    @route()
    def selector(self, **kw):
        self._refuse_when_listing_disabled()
        return super().selector(**kw)

    @route()
    def manager(self, **kw):
        self._refuse_when_listing_disabled()
        return super().manager(**kw)

    @route()
    def create(self, master_pwd, name, lang, password, **post):
        self._refuse_when_listing_disabled()
        return super().create(master_pwd, name, lang, password, **post)

    @route()
    def duplicate(self, master_pwd, name, new_name, neutralize_database=False):
        self._refuse_when_listing_disabled()
        return super().duplicate(
            master_pwd, name, new_name, neutralize_database=neutralize_database)

    @route()
    def drop(self, master_pwd, name):
        self._refuse_when_listing_disabled()
        return super().drop(master_pwd, name)

    @route()
    def rename(self, master_pwd, name, new_name):
        self._refuse_when_listing_disabled()
        return super().rename(master_pwd, name, new_name)

    @route()
    def backup(self, master_pwd, name, backup_format='zip', filestore=True):
        self._refuse_when_listing_disabled()
        return super().backup(
            master_pwd, name, backup_format=backup_format, filestore=filestore)

    @route()
    def restore(self, master_pwd, backup_file, name, copy=False, neutralize_database=False):
        self._refuse_when_listing_disabled()
        return super().restore(
            master_pwd, backup_file, name, copy=copy,
            neutralize_database=neutralize_database)

    @route()
    def change_password(self, master_pwd, master_pwd_new):
        self._refuse_when_listing_disabled()
        return super().change_password(master_pwd, master_pwd_new)

    @route()
    def list(self):
        self._refuse_when_listing_disabled()
        return super().list()
