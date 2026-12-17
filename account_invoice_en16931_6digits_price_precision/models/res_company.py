# Copyright 2026 Le Filament (https://le-filament.com/)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, models


class ResCompany(models.Model):
    _inherit = "res.company"

    @api.model
    def _en16931_price_prec_max_digits(self):
        # Schematron allow up to 6 digits when norm text recommends to limit to 4
        return 6
