# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging

from odoo import Command, api, models

logger = logging.getLogger(__name__)


class AccountInvoiceImport(models.TransientModel):
    _inherit = "account.invoice.import"

    @api.model
    def _prepare_create_invoice_vals(self, parsed_inv, import_config):
        company_fr_dir_line = False
        company_dict = self._get_company_dict(parsed_inv, import_config)
        if company_dict.get("einvoicing_addr"):
            company_fr_dir_line_ident = company_dict["einvoicing_addr"]
            company = import_config["company"]
            company_fr_dir_line = self.env["fr.directory.line"].search(
                [
                    ("partner_id", "=", company.partner_id.id),
                    ("identifier", "=", company_fr_dir_line_ident),
                ],
                limit=1,
            )
            # if company_fr_dir_line and company_fr_dir_line.no_vat_deduction:
            # TODO restore feature no_vat_deduction
            # self._pre_process_parsed_inv_taxes(
            #    parsed_inv, company, force_no_vat_deduction=True
            # )
        vals = super()._prepare_create_invoice_vals(parsed_inv, import_config)
        partner_dict = self._get_partner_dict(parsed_inv, import_config)
        if partner_dict.get("einvoicing_addr"):
            vals["fr_directory_line_identifier"] = partner_dict["einvoicing_addr"]
        if company_fr_dir_line:
            vals["company_fr_directory_line_id"] = company_fr_dir_line.id
            if company_fr_dir_line.state != "active":
                msg = (
                    f"Company directory line state is {company_fr_dir_line.state} "
                    "(should be active)"
                )
                self._warning_log(import_config, msg)
            if company_fr_dir_line.purchase_journal_id:
                msg = (
                    f"Import import forced to journal "
                    f"{company_fr_dir_line.purchase_journal_id.display_name} because "
                    "the destination einvoice address is configured on it."
                )
                vals["journal_id"] = company_fr_dir_line.purchase_journal_id.id
        bpt = self._prepare_business_process_type(
            parsed_inv, company_dict, import_config
        )
        if bpt:
            vals["business_process_type"] = bpt
        if parsed_inv.get("BT-3"):
            odoo_supported_type_codes = dict(
                self.env["account.move"].fields_get("invoice_type_code", "selection")[
                    "invoice_type_code"
                ]["selection"]
            )
            if parsed_inv["BT-3"] in odoo_supported_type_codes:
                vals["invoice_type_code"] = parsed_inv["BT-3"]
        if import_config.get("fr_einvoicing_readable_file_bin") and import_config.get(
            "fr_einvoicing_readable_filename"
        ):
            if not vals.get("attachment_ids"):
                vals["attachment_ids"] = []
            vals["attachment_ids"].append(
                Command.create(
                    {
                        "raw": import_config["fr_einvoicing_readable_file_bin"],
                        "name": import_config["fr_einvoicing_readable_filename"],
                        "res_model": "account.move",
                    }
                )
            )
        return vals

    @api.model
    def _prepare_business_process_type(self, parsed_inv, company_dict, import_config):
        """Return the value of the field business_process_type for BT-23.

        BT-23 is free text in the XML. A value that is not in the selection of the
        field (a PEPPOL profile that is not supported, for example) must not make
        the whole import fail: it is not recorded and we only warn."""
        if not parsed_inv.get("BT-23") or company_dict.get("country_code") != "FR":
            return False
        bpt = f"fr_{parsed_inv['BT-23']}"
        selection = self.env["account.move"].fields_get(
            ["business_process_type"], ["selection"]
        )["business_process_type"]["selection"]
        if bpt in dict(selection):
            return bpt
        msg = (
            f"BT-23 (business process type) '{parsed_inv['BT-23']}' is not "
            "supported by Odoo, so it has not been recorded on the invoice."
        )
        self._warning_log(import_config, msg)
        return False
