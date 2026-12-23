# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging

from odoo import api, models

logger = logging.getLogger(__name__)


class AccountMoveSend(models.AbstractModel):
    _inherit = "account.move.send"

    @api.model
    def _hook_invoice_document_after_pdf_report_render(self, move, invoice_data):
        # This method is defined in the account module as an empty method
        # it is inherited in account_edi_ubl_cii to convert the PDF to factur-x
        # We don't call super() because we want to skip the implementation
        # of the module account_edi_ubl_cii
        invoice_format = move._get_pdf_invoice_format()
        if (
            invoice_format
            and not self.env.context.get("regular_pdf_invoice")
            and invoice_data["pdf_report"].report_type == "qweb-pdf"
        ):
            pdf_values = (
                (
                    not self.env.context.get("custom_template_facturx")
                    and move.invoice_pdf_report_id
                )
                or invoice_data.get("pdf_attachment_values")
                or invoice_data["proforma_pdf_attachment_values"]
            )
            pdf_values["raw"], _data_dict = move._get_en16931_invoice_bin(
                invoice_format
            )
            logger.info(
                f"Qweb invoice {move.display_name} has been converted "
                f"to {invoice_format} by community implementation"
            )
        return
