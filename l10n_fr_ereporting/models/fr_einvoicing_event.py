# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class FrEinvoicingEvent(models.Model):
    _inherit = "fr.einvoicing.event"

    fr_ereporting_id = fields.Many2one(
        "fr.ereporting", string="e-Reporting", readonly=True, check_company=True
    )
