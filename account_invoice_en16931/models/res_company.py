# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models
from odoo.exceptions import UserError


class ResCompany(models.Model):
    _inherit = "res.company"

    en16931_default_pdf_invoice = fields.Selection(
        [
            ("facturx", "Factur-X"),
            ("facturx_ubl", "Factur-X with additional UBL XML attachment"),
            ("pdf_ubl", "PDF invoice with UBL XML attachment"),
            ("none", "Regular PDF invoice"),
        ],
        default="facturx",
        string="Default PDF Invoice Generation",
    )
    no_vat_taxes = fields.Boolean(
        compute="_compute_no_vat_taxes", string="Company has no VAT Taxes"
    )
    no_vat_taxes_vatex_id = fields.Many2one(
        "unece.code.list",
        string="Company VAT Exemption Reason",
        domain=[("type", "=", "tax_vatex")],
        ondelete="restrict",
    )

    def _compute_no_vat_taxes(self):
        rg_res = self.env["account.tax"]._read_group(
            [("company_id", "in", self.ids), ("unece_type_code", "=", "VAT")],
            groupby=["company_id"],
            aggregates=["__count"],
        )
        mapped_data = {company.id: vat_tax_count for (company, vat_tax_count) in rg_res}
        for company in self:
            company.no_vat_taxes = not bool(mapped_data.get(company.id, 0))

    def _en16931_checks(self):
        sale_taxes = self.env["account.tax"].search(
            [("company_id", "=", self.id), ("type_tax_use", "=", "sale")]
        )
        errors = []
        for tax in sale_taxes:
            errors += tax._en16931_check_sale_tax()
        dpo = self.env["decimal.precision"]
        price_prec = dpo.precision_get("Product Price")
        # Source : BR-FR-DEC-03
        # "The amount in an invoice is expressed as a number with 19 digits and cannot
        # have more than 6 decimal places."
        if price_prec > 6:
            errors.append(
                self.env._(
                    "Price decimal precision is %s. For EN16931, "
                    "the maximum value is 6.",
                    price_prec,
                )
            )
        qty_prec = dpo.precision_get("Product Unit of Measure")
        # Source : BR-FR-DEC-02
        # "The quantity invoiced in an invoice is expressed as a number with 19 digits
        # and cannot have more than 4 decimal places."
        if qty_prec > 4:
            errors.append(
                self.env._(
                    "Product Unit of Measure decimal precision is %s. For EN16931, "
                    "the maximum value is 4.",
                    qty_prec,
                )
            )
        if not self.partner_id.country_id:
            errors.append(
                self.env._("Country is not set on company '%s'.", self.display_name)
            )
        if errors:
            raise UserError(
                self.env._(
                    "The following errors have been detected in company %(company)s "
                    "that block EN16931 e-invoicing:\n%(err_msg)s",
                    company=self.display_name,
                    err_msg="\n".join([f"- {error}" for error in errors]),
                )
            )
