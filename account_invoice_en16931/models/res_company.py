# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, fields, models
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
    # TODO v20: new native field 'vat_disabled'... maybe we should use it?
    no_vat_taxes = fields.Boolean(
        compute="_compute_no_vat_taxes", string="Company has no VAT Taxes"
    )
    no_vat_taxes_vatex_code = fields.Selection(
        "_no_vat_taxes_vatex_code_selection",
        string="Company VAT Exemption Reason",
    )

    @api.model
    def _no_vat_taxes_vatex_code_selection(self):
        return (
            self.env["account.tax"]
            ._fields["ubl_cii_tax_exemption_reason_code"]
            ._description_selection(self.env)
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

    @api.model
    def _en16931_price_prec_max_digits(self):
        # Source : AFNOR XP Z12-012 PDF, section 4.4.1 Types de données
        # "Il n'y a pas de règle de nombre de décimales, mais l'usage et surtout la
        # révision de la norme EN16931 limitent les prix unitaires à 4 décimales"
        # But the schematron allow up to 6, so if you want to go up to 6,
        # you can inherit this method
        return 4

    def _en16931_checks(self):
        sale_taxes = self.env["account.tax"].search(
            [("company_id", "=", self.id), ("type_tax_use", "=", "sale")]
        )
        errors = []
        for tax in sale_taxes:
            errors += tax._en16931_check_sale_tax()
        dpo = self.env["decimal.precision"]
        price_prec = dpo.precision_get("Product Price")
        max_price_prec = self._en16931_price_prec_max_digits()
        if price_prec > max_price_prec:
            errors.append(
                self.env._(
                    "Price decimal precision is %(price_prec)s. For EN16931, "
                    "the maximum value is %(max_price_prec)s.",
                    price_prec=price_prec,
                    max_price_prec=max_price_prec,
                )
            )
        qty_prec = dpo.precision_get("Product Unit of Measure")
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
