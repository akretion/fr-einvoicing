# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models


class AccountMove(models.Model):
    _inherit = "account.move"

    def _get_invoice_reference(self):
        """Don't append the partner_ref of the purchase orders to the invoice
        reference when the invoice comes from an e-invoicing flow: the reference
        must keep the supplier invoice number of the e-invoice.

        Used by the onchange 'purchase_vendor_bill_id'/'purchase_id' of the
        purchase module which recomputes the reference of the invoice.
        """
        self.ensure_one()
        if self.fr_einvoicing_flow_id:
            return [self.ref] if self.ref else []
        return super()._get_invoice_reference()
