# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, fields, models


class FrEinvoicingFlow(models.Model):
    _inherit = "fr.einvoicing.flow"

    ereporting_ids = fields.One2many(
        "fr.ereporting", "flow_id", readonly=True, string="eReporting"
    )
    ereporting_id = fields.Many2one(
        "fr.ereporting",
        compute="_compute_ereporting_id",
        store=True,
        string="eReporting",
    )

    @api.depends("ereporting_ids")
    def _compute_ereporting_id(self):
        for flow in self:
            ereporting_id = False
            if flow.ereporting_ids and len(flow.ereporting_ids) == 1:
                ereporting_id = flow.ereporting_ids.id
            flow.ereporting_id = ereporting_id

    def _prepare_event(self, event_dict, odoo_object):
        event_vals = super()._prepare_event(event_dict, odoo_object)
        if odoo_object and isinstance(odoo_object, type(self.env["fr.ereporting"])):
            event_vals["fr_ereporting_id"] = odoo_object.id
        return event_vals

    def _match_odoo_object_from_event(self, event_dict, result):
        if self.type in ("StateTransactionReportLC", "StatePaymentReportLC"):
            domain = [
                ("company_id", "=", self.company_id.id),
                ("identifier", "=", event_dict["invoice_number"]),
            ]
            ereporting = self.env["fr.ereporting"].search(domain, limit=1)
            if not ereporting:
                msg = self.env._(
                    "No FR eReporting found with domain %(domain)s",
                    domain=domain,
                )
                self.env["fr.einvoicing.log"]._warning_log(result, msg)
            return ereporting or None
        return super()._match_odoo_object_from_event(event_dict, result)
