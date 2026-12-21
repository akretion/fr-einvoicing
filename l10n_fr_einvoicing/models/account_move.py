# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging
import os.path

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import RedirectWarning, UserError, ValidationError
from odoo.tools.misc import formatLang

logger = logging.getLogger(__name__)
# set log level of pyfrctc to log level of odoo
pyfrctc_logger = logging.getLogger("pyfrctc")
pyfrctc_logger.setLevel(logger.getEffectiveLevel())

try:
    from pyfrctc import (
        CHORUS_ATTACHMENT_ALLOWED_EXTENSIONS,
        CHORUS_ATTACHMENT_FILENAME_MAX,
        CHORUS_ATTACHMENT_FILESIZE_MAX_MB,
        get_flow,
    )
except (OSError, ImportError) as err:
    logger.debug("Cannot import pyfrctc. Error details below.")
    logger.debug(err)


class AccountMove(models.Model):
    _inherit = "account.move"

    fr_directory_company_entity_type = fields.Selection(
        related="company_id.partner_id.fr_directory_entity_type",
        string="Company Directory Entity Type",
    )
    fr_directory_partner_entity_type = fields.Selection(
        related="commercial_partner_id.fr_directory_entity_type",
        string="Customer Directory Entity Type",
    )
    fr_directory_line_id = fields.Many2one(
        "fr.directory.line",
        compute="_compute_fr_directory_line_id",
        store=True,
        precompute=True,
        readonly=False,
        tracking=True,
        # No ondelete="restrict" here on purpose: A "restrict" constraint makes the
        # partner merge wizard fail, because this wizard deletes the duplicated
        # directory lines in SQL, which is the expected behaviour here. A manual
        # deletion is still blocked by the unlink() override of
        # fr.directory.line.
        ondelete="set null",
        string="Directory Line",
        domain="[('partner_id', '=', commercial_partner_id), ('state', '=', 'active')]",
    )
    # fr_directory_line_identifier is NOT a related field because, for a supplier
    # invoice, the supplier may not have its directory lines in Odoo, so we would
    # just write the identifier as a Char on the field below
    fr_directory_line_identifier = fields.Char(
        compute="_compute_fr_directory_line_identifier",
        store=True,
        readonly=False,
        string="Directory Line Identifier",
    )
    company_partner_id = fields.Many2one(
        related="company_id.partner_id", string="Company Partner"
    )
    company_fr_directory_line_id = fields.Many2one(
        "fr.directory.line",
        compute="_compute_company_fr_directory_line_id",
        store=True,
        precompute=True,
        readonly=False,
        ondelete="restrict",
        string="Company Directory Line",
        domain="[('partner_id', '=', company_partner_id), ('state', '=', 'active')]",
    )
    fr_einvoicing_flow_id = fields.Many2one(
        "fr.einvoicing.flow",
        readonly=True,
        string="Flow",
        copy=False,
        check_company=True,
    )
    fr_einvoicing_flow_state = fields.Selection(
        related="fr_einvoicing_flow_id.state", store=True, string="Flow State"
    )
    fr_einvoicing_flow_submitted_at = fields.Datetime(
        related="fr_einvoicing_flow_id.submitted_at", store=True, string="Flow Sent on"
    )
    fr_einvoicing_event_ids = fields.One2many(
        "fr.einvoicing.event", "move_id", readonly=True, string="Events"
    )
    fr_einvoicing_last_event_id = fields.Many2one(
        "fr.einvoicing.event",
        compute="_compute_last_event",
        store=True,
        check_company=True,
        string="Last Event",
    )
    fr_einvoicing_last_event_decoration = fields.Char(
        related="fr_einvoicing_last_event_id.status_decoration", store=True
    )
    fr_einvoicing_last_event_status = fields.Selection(
        related="fr_einvoicing_last_event_id.status",
        store=True,
        string="Last Event Status",
    )
    fr_einvoicing_show_readable_invoice_button = fields.Boolean(readonly=True)
    fr_einvoicing_required = fields.Boolean(
        compute="_compute_einvoicing_required",
        string="E-invoicing Required",
    )

    _fr_einvoicing_flow_unique = models.UniqueIndex(
        "(fr_einvoicing_flow_id)",
        "Each invoice must be linked to a different flow.",
    )

    @api.depends("fr_einvoicing_event_ids")
    def _compute_last_event(self):
        for move in self:
            last_event_id = (
                move.fr_einvoicing_event_ids
                and move.fr_einvoicing_event_ids[0].id
                or False
            )
            move.fr_einvoicing_last_event_id = last_event_id

    @api.depends("company_id", "partner_id")
    def _compute_fr_directory_line_id(self):
        for move in self:
            fr_directory_line_id = False
            cpartner = move.commercial_partner_id
            if (
                move.is_sale_document()
                and move.company_id._fr_ctc_is_vat_registered()
                and cpartner.fr_directory_entity_type in ("private", "public")
            ):
                if move.partner_id.default_fr_directory_line_id:
                    fr_directory_line_id = (
                        move.partner_id.default_fr_directory_line_id.id
                    )
                elif cpartner.default_fr_directory_line_id:
                    fr_directory_line_id = cpartner.default_fr_directory_line_id.id
                if not fr_directory_line_id:
                    dir_lines = self.env["fr.directory.line"].search(
                        [("partner_id", "=", cpartner.id), ("state", "=", "active")]
                    )
                    if len(dir_lines) == 1:
                        fr_directory_line_id = dir_lines.id
            move.fr_directory_line_id = fr_directory_line_id

    @api.depends(
        "fr_directory_company_entity_type",
        "fr_directory_partner_entity_type",
        "move_type",
        "company_id.fr_ctc_send_out_invoice",
    )
    def _compute_einvoicing_required(self):
        for move in self:
            fr_einvoicing_required = False
            send_out_invoice = move.company_id.fr_ctc_send_out_invoice
            if (
                move.is_sale_document()
                and move.fr_directory_company_entity_type == "private"
            ):
                if (
                    send_out_invoice == "all"
                    and move.fr_directory_partner_entity_type in ("public", "private")
                ):
                    fr_einvoicing_required = True
                elif (
                    send_out_invoice == "b2b"
                    and move.fr_directory_partner_entity_type == "private"
                ):
                    fr_einvoicing_required = True
                elif (
                    send_out_invoice == "b2g"
                    and move.fr_directory_partner_entity_type == "public"
                ):
                    fr_einvoicing_required = True
            move.fr_einvoicing_required = fr_einvoicing_required

    @api.depends("fr_directory_line_id")
    def _compute_fr_directory_line_identifier(self):
        for move in self:
            if move.fr_directory_line_id:
                move.fr_directory_line_identifier = move.fr_directory_line_id.identifier

    @api.depends("company_id")
    def _compute_company_fr_directory_line_id(self):
        for move in self:
            company_fr_directory_line_id = False
            if (
                move.is_sale_document()
                and move.company_id
                and move.company_id._fr_ctc_is_vat_registered()
            ):
                comp_partner = move.company_id.partner_id
                if comp_partner.default_fr_directory_line_id:
                    company_fr_directory_line_id = (
                        comp_partner.default_fr_directory_line_id
                    )
                elif comp_partner.fr_directory_line_ids:
                    company_fr_directory_line_id = (
                        comp_partner.fr_directory_line_ids.filtered(
                            lambda x: x.state == "active"
                        )[:1]
                    )
            move.company_fr_directory_line_id = company_fr_directory_line_id

    @api.constrains("business_process_type", "commercial_partner_id")
    def _check_business_process_type_b2g(self):
        for move in self:
            if move.is_sale_document():
                # Rule BR-FR-CPRO-23
                if (
                    move.business_process_type == "fr_S3"
                    and move.commercial_partner_id.fr_directory_entity_type != "public"
                ):
                    raise ValidationError(
                        self.env._(
                            "Business Process Type 'S3' can only be used for a "
                            "public-sector customer (rule BR-FR-CPRO-23). On invoice "
                            "'%(invoice)s', Business Process Type is 'S3' but the "
                            "customer (%(partner)s) is not a public-sector customer.",
                            invoice=move.display_name,
                            partner=self.commercial_partner_id.display_name,
                        )
                    )
                # Rule BR-FR-CPRO-24
                if (
                    move.business_process_type == "fr_S5"
                    and move.commercial_partner_id.fr_directory_entity_type == "public"
                ):
                    raise ValidationError(
                        self.env._(
                            "Business Process Type 'S5' cannot be used for a "
                            "public-sector customer (rule BR-FR-CPRO-24). On invoice "
                            "'%(invoice)s', the customer (%(partner)s) is a "
                            "public-sector customer but Business Process Type "
                            "has been set to 'S5'.",
                            invoice=move.display_name,
                            partner=self.commercial_partner_id.display_name,
                        )
                    )

    def unlink(self):
        for move in self:
            if move.fr_einvoicing_flow_id and not self.env.context.get(
                "fr_einvoicing_force_unlink"
            ):
                msg = self.env._(
                    "Invoice '%(invoice)s' is linked to flow '%(flow)s', "
                    "so you cannot delete it.",
                    invoice=move.display_name,
                    flow=move.fr_einvoicing_flow_id.display_name,
                )
                if move.state != "cancel":
                    add_msg = self.env._("You can cancel it instead.")
                    msg = f"{msg} {add_msg}"
                raise UserError(msg)
        return super().unlink()

    def _fr_directory_sync_action_server(self):
        """Used by the ir.actions.server called by RedirectWarning()"""
        action = {}
        if self.env.context.get("fr_directory_sync_move_id"):
            move = self.browse(self.env.context["fr_directory_sync_move_id"])
            partner = move.commercial_partner_id
            try:
                partner._fr_directory_sync_logs(
                    move.company_id, "Invoice Redirect Warning"
                )
                move.message_post(
                    body=Markup(
                        self.env._(
                            "Directory sync of <a href=# data-oe-model=res.partner "
                            "data-oe-id=%(partner_id)s>%(partner_name)s</a>.",
                            partner_id=partner.id,
                            partner_name=partner.display_name,
                        )
                    )
                )
            except Exception as err:
                logger.warning(
                    "Failed to sync directory for partner %s. Error: %s",
                    move.commercial_partner_id.display_name,
                    err,
                )
                move.message_post(
                    body=Markup(
                        self.env._(
                            "Failed to sync directory for partner <a href=# "
                            "data-oe-model=res.partner "
                            "data-oe-id=%(partner_id)s>%(partner_name)s</a>."
                            "<br/>Error: %(err)s",
                            partner_id=partner.id,
                            partner_name=partner.display_name,
                            err=str(err),
                        )
                    )
                )
            action = self.env["ir.actions.actions"]._for_xml_id(
                "account.action_move_out_invoice_type"
            )
            action.update(
                {
                    "views": False,
                    "view_id": False,
                    "res_id": move.id,
                    "view_mode": "form,list",
                }
            )
        else:
            logger.error("Missing key fr_directory_sync_move_id in context")
        return action

    def _fr_ctc_should_create_flow(self):
        """
        Hook used to bypass the creation of the FR e-invoicing flow.
        """
        self.ensure_one()
        # SuperPDP doesn't support internal invoices/refunds,
        # we skip them until it is supported.
        return not (
            self.company_id.fr_ctc_accredited_platform == "superpdp"
            and self.fr_einvoicing_internal
        )

    def _post(self, soft=True):
        skip_en16931_checks_upon_post = True
        for move in self:
            company = move.company_id
            if move.is_sale_document() and company._fr_ctc_is_vat_registered(
                raise_if_misconfigured=True
            ):
                move._fr_ctc_sale_document_post_checks()
                skip_en16931_checks_upon_post = False
                if move.fr_einvoicing_required and move._fr_ctc_should_create_flow():
                    move._fr_ctc_sale_document_create_flow()
            if (
                move.is_purchase_document()
                and move.fr_einvoicing_flow_id
                and company.fr_ctc_event_auto_send_approved
                and move._fr_ctc_lifecycle_event_allowed()
                and not move.fr_einvoicing_event_ids.filtered(
                    lambda ev: ev.status == "approved"
                )
            ):
                move._fr_ctc_create_simple_event("approved")
        return super(
            AccountMove,
            self.with_context(
                skip_en16931_checks_upon_post=skip_en16931_checks_upon_post
            ),
        )._post(soft=soft)

    def _fr_ctc_sale_document_create_flow(self):
        self.ensure_one()
        if self.commercial_partner_id.fr_directory_entity_type in ("public", "private"):
            flow_vals = self._fr_ctc_prepare_flow()
            flow = self.env["fr.einvoicing.flow"].sudo().create(flow_vals)
            self.sudo().write({"fr_einvoicing_flow_id": flow.id})
            logger.info(
                "Flow ID %s created for customer invoice %s ID %d",
                flow.id,
                self.display_name,
                self.id,
            )

    def _fr_ctc_commercial_partner_dir_sync(self):
        self.ensure_one()
        cpartner = self.commercial_partner_id
        company = self.company_id
        dir_sync_done = False
        try:
            cpartner._fr_directory_sync_logs(company, self.display_name)
            self._compute_fr_directory_line_id()
            dir_sync_done = True
            self.message_post(
                body=Markup(
                    self.env._(
                        "Successful directory sync of the french entity "
                        "<a href=# data-oe-model=res.partner "
                        "data-oe-id=%(partner_id)s>%(partner_name)s</a> "
                        "that didn't have any directory status. "
                        "New directory status: "
                        "<strong>%(new_entity_type)s</strong>.",
                        partner_id=cpartner.id,
                        partner_name=cpartner.display_name,
                        new_entity_type=dict(
                            cpartner._fields[
                                "fr_directory_entity_type"
                            ]._description_selection(self.env)
                        ).get(cpartner.fr_directory_entity_type),
                    )
                )
            )
        except Exception as err:
            logger.warning(
                "Failed to update partner (triggered from customer "
                "invoice/refund %s): %s",
                self.display_name,
                err,
            )
            self.message_post(
                body=Markup(
                    self.env._(
                        "Directory sync of the french entity "
                        "<a href=# data-oe-model=res.partner "
                        "data-oe-id=%(partner_id)s>%(partner_name)s</a> "
                        "that didn't have any directory status "
                        "<strong>failed</strong>.<br/>Error: %(err)s.",
                        partner_id=cpartner.id,
                        partner_name=cpartner.display_name,
                        err=str(err),
                    )
                )
            )
        return dir_sync_done

    def _fr_ctc_sale_document_post_checks(self):  # noqa: C901
        self.ensure_one()
        today = fields.Date.context_today(self)
        cpartner = self.commercial_partner_id
        company = self.company_id
        dir_sync_done = False
        if cpartner._fr_directory_should_sync_upon_confirmation():
            dir_sync_done = self._fr_ctc_commercial_partner_dir_sync()
        if cpartner.fr_directory_entity_type in ("public", "private"):
            if (
                company.fr_ctc_directory_sync_on_invoice_post
                in ("blocking", "not_blocking")
                and not dir_sync_done
            ):
                if (
                    cpartner.fr_directory_last_sync_date
                    and cpartner.fr_directory_last_sync_date >= today
                ):
                    self.message_post(
                        body=Markup(
                            self.env._(
                                "No query to the directory because the last "
                                "directory sync of "
                                "<a href=# data-oe-model=res.partner "
                                "data-oe-id=%(partner_id)s>%(partner_name)s</a> "
                                "was today.",
                                partner_id=cpartner.id,
                                partner_name=cpartner.display_name,
                            )
                        )
                    )
                else:
                    try:
                        cpartner._fr_directory_sync_logs(company, self.display_name)
                        dir_sync_done = True
                        self.message_post(
                            body=Markup(
                                self.env._(
                                    "Successful directory sync of "
                                    "<a href=# data-oe-model=res.partner "
                                    "data-oe-id=%(partner_id)s>%(partner_name)s</a> "
                                    "upon confirmation.",
                                    partner_id=cpartner.id,
                                    partner_name=cpartner.display_name,
                                )
                            )
                        )
                    except Exception as err:
                        if company.fr_ctc_directory_sync_on_invoice_post == "blocking":
                            raise UserError(
                                self.env._(
                                    "Failed to query the directory for partner "
                                    "'%(partner)s'. Error: %(err)s",
                                    partner=cpartner.display_name,
                                    err=err,
                                )
                            ) from err
                        else:
                            logger.warning(
                                "Failed to update the directory for partner %s ID %s. "
                                "Error: %s",
                                cpartner.display_name,
                                cpartner.id,
                                err,
                            )
                            self.message_post(
                                body=Markup(
                                    self.env._(
                                        "Directory sync of "
                                        "<a href=# data-oe-model=res.partner "
                                        "data-oe-id=%(partner_id)s>%(partner_name)s"
                                        "</a> <strong>failed</strong>."
                                        "<br/>Error: %(err)s.",
                                        partner_id=cpartner.id,
                                        partner_name=cpartner.display_name,
                                        err=str(err),
                                    )
                                )
                            )
            err_msg = cpartner._fr_directory_confirm_common_checks()
            if err_msg:
                self._fr_ctc_raise_error(err_msg, dir_sync_done)
            if not self.fr_directory_line_id:
                err_msg = self.env._(
                    "No directory line selected on invoice '%s'.", self.display_name
                )
                self._fr_ctc_raise_error(err_msg, dir_sync_done)
            err_msg = self.fr_directory_line_id._confirm_common_checks(
                self.ref, self.display_name
            )
            if err_msg:
                self._fr_ctc_raise_error(err_msg, dir_sync_done)
            if not self.company_fr_directory_line_id:
                raise UserError(
                    self.env._(
                        "No company directory line selected on invoice '%s'.",
                        self.display_name,
                    )
                )
            if self.company_fr_directory_line_id.state != "active":
                raise UserError(
                    self.env._(
                        "On '%(invoice)s', the selected company directory line "
                        "'%(dir_line)s' is not active.",
                        dir_line=self.company_fr_directory_line_id.display_name,
                        invoice=self.display_name,
                    )
                )
        if cpartner.fr_directory_entity_type == "public":  # Chorus Pro checks
            if not company.partner_id._get_siret():  # BR-FR-CPRO-03
                raise UserError(
                    self.env._(
                        "Invoice '%(invoice)s' is for a public entity and will be "
                        "routed to Chorus Pro, so company '%(company)s' "
                        "must have a SIRET.",
                        invoice=self.display_name,
                        company=company.display_name,
                    )
                )
            if (
                not self.preferred_payment_method_line_id
                and self.move_type == "out_invoice"
            ):
                raise UserError(
                    self.env._(
                        "Missing Payment Method on invoice '%(invoice)s'. "
                        "This information is required for Chorus Pro.",
                        invoice=self.display_name,
                    )
                )
            # BR-FR-CPRO-30
            for attach in self.invoice_attachment_ids:
                self._fr_ctc_check_chorus_attachment(attach)

    def _fr_ctc_check_chorus_attachment(self, attach):
        # https://communaute.chorus-pro.gouv.fr/pieces-jointes-dans-chorus-pro-quelques-regles-a-respecter/ # noqa: B950,E501
        self.ensure_one()
        if len(attach.name) > CHORUS_ATTACHMENT_FILENAME_MAX:
            raise UserError(
                self.env._(
                    "On Chorus Pro, invoice attachment filenames "
                    "must have %(filename_max)s caracters maximum "
                    "(extension included). On invoice '%(invoice)s', "
                    "attachment filename '%(filename)s' has %(filename_size)s "
                    "caracters.",
                    filename_max=CHORUS_ATTACHMENT_FILENAME_MAX,
                    filename=attach.name,
                    invoice=self.display_name,
                    filename_size=len(attach.name),
                )
            )
        filename, file_extension = os.path.splitext(attach.name)
        if not file_extension:
            raise UserError(
                self.env._(
                    "On Chorus Pro, invoice attachments must have an extension. "
                    "On invoice '%(invoice)s', attachment '%(filename)s' doesn't "
                    "have any extension.",
                    invoice=self.display_name,
                    filename=attach.name,
                )
            )
        if file_extension.upper() not in CHORUS_ATTACHMENT_ALLOWED_EXTENSIONS:
            raise UserError(
                self.env._(
                    "On Chorus Pro, the allowed file extensions for "
                    "invoice attachments are: %(extension_list)s.\n"
                    "On invoice '%(invoice)s', attachment '%(filename)s' "
                    "has extension '%(extension)s' which is not part of this list.",
                    extension_list=", ".join(CHORUS_ATTACHMENT_ALLOWED_EXTENSIONS),
                    invoice=self.display_name,
                    filename=attach.name,
                    extension=file_extension.upper(),
                )
            )
        if not attach.file_size:
            raise UserError(
                self.env._(
                    "On invoice '%(invoice)s', the size of the attachment "
                    "'%(filename)s' is 0.",
                    invoice=self.display_name,
                    filename=attach.name,
                )
            )
        filesize_mo = round(attach.file_size / (1024 * 1024), 1)
        if filesize_mo >= CHORUS_ATTACHMENT_FILESIZE_MAX_MB:
            raise UserError(
                self.env._(
                    "On Chorus Pro, each attachment cannot exceed %(size_max)s Mb. "
                    "On invoice '%(invoice)s', the size of attachment '%(filename)s' "
                    "is %(size)s Mb.",
                    size_max=CHORUS_ATTACHMENT_FILESIZE_MAX_MB,
                    invoice=self.display_name,
                    filename=attach.name,
                    size=formatLang(self.env, filesize_mo),
                )
            )

    def _fr_ctc_raise_error(self, err_msg, dir_sync_done):
        self.ensure_one()
        if dir_sync_done:
            action = self.env.ref(
                "l10n_fr_einvoicing.fr_directory_sync_invoice_redirect_warning"
            )
            raise RedirectWarning(
                err_msg,
                action.id,
                self.env._("Sync Customer Directory Now"),
                additional_context={"fr_directory_sync_move_id": self.id},
            )
        else:
            raise UserError(err_msg)

    def button_cancel(self):
        if (
            len(self) == 1
            and self.is_purchase_document()
            and self.fr_einvoicing_flow_id
            and not self.env.context.get("by_pass_refusal_event_wizard")
            and not self.fr_einvoicing_event_ids.filtered(
                lambda x: x.status == "refused"
            )
        ):
            action = self.env["ir.actions.actions"]._for_xml_id(
                "l10n_fr_einvoicing.fr_einvoicing_account_move_cancel_action"
            )
            return action
        return super().button_cancel()

    def _check_draftable(self):
        for move in self:
            if (
                move.is_sale_document()
                and move.company_id._fr_ctc_is_vat_registered()
                and not self.env.context.get("sudo_draftable_fr_einvoicing_flow")
            ):
                if move.fr_einvoicing_flow_id:
                    if move.fr_einvoicing_flow_id.state == "created":
                        logger.info(
                            f"Deleting flow {move.fr_einvoicing_flow_id.display_name} "
                            f"ID {move.fr_einvoicing_flow_id.id} state created to "
                            f"allow back to draft of invoice {move.display_name} "
                            f"ID {move.id}"
                        )
                        move.message_post(
                            body=self.env._(
                                "Deleting the eInvoicing flow that was only in "
                                "created state because of the reset to draft."
                            )
                        )
                        move.sudo().fr_einvoicing_flow_id.unlink()
                    else:
                        raise UserError(
                            self.env._(
                                "You cannot reset to draft '%s' because it is linked "
                                "to an eInvoicing flow that has already been "
                                "generated.",
                                move.display_name,
                            )
                        )
                elif move.is_move_sent:
                    cpartner = move.commercial_partner_id
                    dir_sync_done = False
                    if cpartner._fr_directory_should_sync_upon_confirmation():
                        dir_sync_done = move._fr_ctc_commercial_partner_dir_sync()
                    if move.fr_einvoicing_required:
                        err_msg = self.env._(
                            "You cannot reset to draft '%s' because this "
                            "invoice has been sent to the customer but not via "
                            "the AP and, once you will have confirmed the invoice "
                            "again, it would have to be sent to the AP.",
                            move.display_name,
                        )
                        move._fr_ctc_raise_error(err_msg, dir_sync_done)
        return super()._check_draftable()

    def _fr_ctc_prepare_flow(self):
        self.ensure_one()
        partner_entity_type = self.commercial_partner_id.fr_directory_entity_type
        if partner_entity_type == "private":
            processing_rule = "B2B"
        elif partner_entity_type == "public":
            processing_rule = "B2G"
        else:
            processing_rule = "OutOfScope"
        invoice_format = self.company_id.fr_ctc_send_invoice_format or "facturx"
        invoice_format2SYNTAX = {
            "facturx": "Factur-X",
            "ubl_pdf": "UBL",
            "ubl": "UBL",
            "cii_pdf": "CII",
            "cii": "CII",
        }
        vals = {
            "direction": "out",
            "syntax": invoice_format2SYNTAX[invoice_format],
            "invoice_format": invoice_format,
            "processing_rule": processing_rule,
            "type": "CustomerInvoice",
            "company_id": self.company_id.id,
        }
        return vals

    def fr_ctc_send_invoice_immediately_button(self):
        self.ensure_one()
        assert self.fr_einvoicing_required
        assert self.state == "posted"
        flow = self.fr_einvoicing_flow_id
        assert flow
        assert flow.state in ("created", "generated")
        result = {
            "log_type": "flow_generate_and_send",
            "log_origin": "Send button from invoice",
            "company_id": self.company_id.id,
            "logs": [],
            "updated_count": 0,
        }
        if flow.state == "created":
            flow._generate(result)
            # reset the "updated_count", to have a proper msg in the notif pop-up
            result["updated_count"] = 0
        if flow.state == "generated":
            session = self.company_id._fr_ctc_get_session()
            flow._send(session, result)
        return self.env["fr.einvoicing.flow"]._create_log_prepare_notif_action(
            result,
            self.env._("%(count)s flow(s) successfully sent."),
            self.env._("No flow sent."),
            self.env._("%(count)s flow(s) failed to be sent: see logs for error."),
        )

        # write is_move_sent=True is made by the _send() method

    def _fr_ctc_vendor_siren(self):
        """Return the SIREN of the vendor of a vendor bill/refund, or None."""
        self.ensure_one()
        if self.commercial_partner_id:
            return self.commercial_partner_id._get_siren()
        import_partner_data = getattr(self, "import_partner_data", None)
        if import_partner_data:
            return import_partner_data.get("siren") or None
        return None

    def _fr_ctc_lifecycle_event_allowed(self):
        """Return True if the life cycle events (In Hand, Approved, Payment Sent...)
        of this invoice can be sent to the accredited platform.
        On a vendor bill/refund, the French rules for the CDAR life cycle message
        require the SIREN of the vendor (MDT-129 with schemeID 0002, rule
        BR-FR-CDV-13/MDT-129-2 of the FNFE-MPE Schematron). The accredited platforms
        refuse the message when the vendor has no SIREN, for example a vendor
        from another country received via Peppol."""
        self.ensure_one()
        if self.is_purchase_document():
            return bool(self._fr_ctc_vendor_siren())
        return True

    def _fr_ctc_prepare_simple_event(self, status):
        self.ensure_one()
        vals = {
            "move_id": self.id,
            "company_id": self.company_id.id,
            "status": status,
            "direction": "out",
        }
        return vals

    def _fr_ctc_create_simple_event(self, status, post_message=True):
        self.ensure_one()
        event_vals = self._fr_ctc_prepare_simple_event(status)
        event = self.env["fr.einvoicing.event"].sudo().create(event_vals)
        if post_message:
            self.message_post(
                body=Markup(
                    self.env._(
                        "Event <a href=# data-oe-model=fr.einvoicing.event "
                        "data-oe-id=%(event_id)s>%(event)s</a> "
                        "created automatically by Odoo.",
                        event=event.display_name,
                        event_id=event.id,
                    )
                )
            )
        return event

    def _fr_ctc_activity_warning_event_users(self, event):
        """Get users that will get a mail.activity when an event is received
        on an invoice. This method also fixes the conditions for the activity
        to be sent"""
        self.ensure_one()
        users = False
        if self.is_sale_document() and event.status_decoration in ("danger", "warning"):
            company = self.company_id
            users = company.fr_ctc_activity_warning_event_user_ids
            if company.fr_ctc_activity_warning_event_invoice_creator:
                users |= self.create_uid
            if company.fr_ctc_activity_warning_event_salesman and self.user_id:
                users |= self.user_id
        return users

    def _fr_ctc_prepare_activity_warning_event(self, event):
        # Field user_id is added later in the code, to avoid calling this method
        # too many times
        mail_activity_vals = {
            "res_id": self.id,
            "res_model_id": self.env.ref("account.model_account_move").id,
            "activity_type_id": self.env.ref(
                "l10n_fr_einvoicing.warning_invoice_event_mail_activity_type"
            ).id,
            "summary": self.env._(
                "Event %(event)s received on %(invoice)s",
                event=event.display_name,
                invoice=self.with_context(input_full_display_name=True).display_name,
            ),
            "note": event.infos,
            "automated": True,
        }
        return mail_activity_vals

    def fr_ctc_get_readable_invoice_button(self):
        self.ensure_one()
        attach_vals = self._fr_ctc_prepare_readable_attachment()
        attach = self.env["ir.attachment"].create(attach_vals)
        self.write({"fr_einvoicing_show_readable_invoice_button": False})
        msg = self.env._(
            "File %s added to the attachments of the vendor bill.", attach.name
        )
        action = {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "title": self.env._("Readable invoice successfully downloaded"),
                "message": msg,
            },
        }
        return action

    @api.model
    def _fr_ctc_prepare_readable_filename(self, invoice_number):
        """Generate filename for the readable attacg generated by the AP"""
        filename_list = [self.env._("readable_generated_by_AP")]
        if invoice_number:
            filename_list.append(invoice_number.replace("/", "_"))
        filename = f"{'-'.join(filename_list)}.pdf"
        return filename

    def _fr_ctc_prepare_readable_attachment(self):
        self.ensure_one()
        flow = self.fr_einvoicing_flow_id
        assert flow
        assert flow.direction == "in"
        assert flow.identifier
        assert self.is_purchase_document()
        company = self.company_id
        try:
            session = company._fr_ctc_get_session()
            readable_file_bin = get_flow(
                session, flow.identifier, doc_type="ReadableView"
            )
        except Exception as err:
            raise UserError(
                self.env._(
                    "Failed to get the readable version of vendor bill/refund "
                    "%(invoice)s. Error: %(err)s",
                    invoice=self.display_name,
                    err=err,
                )
            ) from err
        inv_number = self.ref or self.name
        vals = {
            "res_model": self._name,
            "res_id": self.id,
            "name": self._fr_ctc_prepare_readable_filename(inv_number),
            "raw": readable_file_bin,
        }
        return vals

    def _en16931_prepare_partner_data(self, speedy):
        self.ensure_one()
        partner_vals = super()._en16931_prepare_partner_data(speedy)
        if self.fr_directory_line_id:
            partner_vals["einvoicing_addr"] = self.fr_directory_line_id.identifier
            partner_vals["einvoicing_addr_schemeid"] = "0225"
        if self.fr_directory_partner_entity_type == "public":
            if self.fr_directory_line_id.type == "routing_code":
                partner_vals["identifiers"]["0240"] = (
                    self.fr_directory_line_id.routing_code
                )
                partner_vals["contacts"] = [
                    {"name": self.fr_directory_line_id.routing_code_name}
                ]
            if self.env.context.get("chorus_old_xml_syntax"):
                siret = self.commercial_partner_id._get_siret(raise_if_none=True)
                partner_vals["legal_identifier"] = siret
                partner_vals["legal_identifier_schemeid"] = "0009"
        return partner_vals

    def _en16931_prepare_company_data(self, speedy):
        self.ensure_one()
        company_vals = super()._en16931_prepare_company_data(speedy)
        if self.company_fr_directory_line_id:
            company_vals["einvoicing_addr"] = (
                self.company_fr_directory_line_id.identifier
            )
            company_vals["einvoicing_addr_schemeid"] = "0225"
        if self.fr_directory_partner_entity_type == "public" and self.env.context.get(
            "chorus_old_xml_syntax"
        ):
            siret = self.company_id.partner_id._get_siret(raise_if_none=True)
            company_vals["legal_identifier"] = siret
            company_vals["legal_identifier_schemeid"] = "0009"
        return company_vals

    def _prepare_en16931_dict(self, speedy, pdf_invoice_bin=False):
        data_dict = super()._prepare_en16931_dict(
            speedy, pdf_invoice_bin=pdf_invoice_bin
        )
        if self.fr_directory_partner_entity_type == "public" and self.env.context.get(
            "chorus_old_xml_syntax"
        ):
            data_dict["BT-10"] = self.fr_directory_line_id.routing_code
            if self.payment_state == "paid":
                data_dict["BT-23"] = "A2"
            else:
                data_dict["BT-23"] = "A1"
        return data_dict

    def _prepare_bg1(self, speedy):
        res = super()._prepare_bg1(speedy)
        if self.fr_directory_partner_entity_type == "public":
            res.append({"BT-21": "ADN", "BT-22": "B2G"})
        return res

    def _fr_ctc_in_invoice_import_post_process(self, flow_vals, result):
        self.ensure_one()
        assert self.move_type in ("in_invoice", "in_refund")
        log_obj = self.env["fr.einvoicing.log"]
        if self.company_id.fr_ctc_event_auto_send_in_hand:
            if self._fr_ctc_lifecycle_event_allowed():
                event = self._fr_ctc_create_simple_event("in_hand")
                msg = (
                    f"In hand event ID {event.id} successfully created "
                    f"for invoice {self.display_name} ID {self.id}"
                )
            else:
                msg = (
                    f"No In hand event created for invoice "
                    f"{self.display_name} ID {self.id} because its vendor "
                    f"has no SIREN"
                )
            log_obj._info_log(result, msg)
        if (
            self.move_type == "in_invoice"
            and self.invoice_type_code == "384"
            and self.partner_id
            and "data_dict" in flow_vals
            and isinstance(flow_vals["data_dict"], dict)
        ):
            data_dict = flow_vals["data_dict"]
            if (
                len(data_dict.get("BG-3", [])) == 1
                and isinstance(data_dict["BG-3"][0], dict)
                and data_dict["BG-3"][0].get("BT-25")
            ):
                prev_invoice_number = data_dict["BG-3"][0]["BT-25"]
                domain = [
                    ("company_id", "=", self.company_id.id),
                    ("move_type", "=", "in_invoice"),
                    ("commercial_partner_id", "=", self.commercial_partner_id.id),
                    ("ref", "=", prev_invoice_number),
                    ("fr_einvoicing_flow_id", "!=", False),
                ]
                prev_invoice = self.search(domain, limit=1)
                if prev_invoice:
                    msg = (
                        f"Vendor bill {self.display_name} (ID {self.id}) "
                        f"is a corrective invoice: it is supposed to replace "
                        f"invoice {prev_invoice.display_name} (ID {prev_invoice.id})"
                        f"which is currently in state '{prev_invoice.state}'"
                    )
                    log_obj._info_log(result, msg)
                    if (
                        prev_invoice.state == "draft"
                        and not prev_invoice._fr_ctc_lifecycle_event_allowed()
                    ):
                        # No cancel event for a vendor without SIREN
                        prev_invoice.with_context(
                            by_pass_refusal_event_wizard=True
                        ).button_cancel()
                        prev_invoice.message_post(
                            body=Markup(
                                self.env._(
                                    "Following the reception of the corrective "
                                    "vendor bill "
                                    "<a href=# data-oe-model=account.move "
                                    "data-oe-id=%(move_id)s>%(move_name)s</a> which "
                                    "is supposed to replace this vendor bill, "
                                    "it has been automatically cancelled by Odoo. "
                                    "No cancel event has been created because the "
                                    "vendor has no SIREN.",
                                    move_id=self.id,
                                    move_name=self.display_name,
                                )
                            )
                        )
                        self.message_post(
                            body=Markup(
                                self.env._(
                                    "This is a <strong>corrective invoice</strong> "
                                    "which is supposed to replace invoice "
                                    "<a href=# data-oe-model=account.move "
                                    "data-oe-id=%(prev_invoice_id)s>"
                                    "%(prev_invoice_name)s</a>. "
                                    "That vendor bill has been cancelled. No cancel "
                                    "event has been issued because the vendor has "
                                    "no SIREN.",
                                    prev_invoice_id=prev_invoice.id,
                                    prev_invoice_name=prev_invoice.display_name,
                                )
                            )
                        )
                    elif prev_invoice.state == "draft":
                        prev_invoice.with_context(
                            by_pass_refusal_event_wizard=True
                        ).button_cancel()
                        cancel_event = prev_invoice._fr_ctc_create_simple_event(
                            "cancelled", post_message=False
                        )
                        prev_invoice.message_post(
                            body=Markup(
                                self.env._(
                                    "Following the reception of the corrective "
                                    "vendor bill "
                                    "<a href=# data-oe-model=account.move "
                                    "data-oe-id=%(move_id)s>%(move_name)s</a> which "
                                    "is supposed to replace this vendor bill, "
                                    "it has been automatically cancelled by Odoo and a "
                                    "<a href=# data-oe-model=fr.einvoicing.event "
                                    "data-oe-id=%(event_id)s>cancel event</a> "
                                    "has been created.",
                                    move_id=self.id,
                                    move_name=self.display_name,
                                    event_id=cancel_event.id,
                                )
                            )
                        )
                        self.message_post(
                            body=Markup(
                                self.env._(
                                    "This is a <strong>corrective invoice</strong> "
                                    "which is supposed to replace invoice "
                                    "<a href=# data-oe-model=account.move "
                                    "data-oe-id=%(prev_invoice_id)s>"
                                    "%(prev_invoice_name)s</a>. "
                                    "That vendor bill has been cancelled and a "
                                    "<a href=# data-oe-model=fr.einvoicing.event "
                                    "data-oe-id=%(event_id)s>cancel event</a> "
                                    "has been issued.",
                                    prev_invoice_id=prev_invoice.id,
                                    prev_invoice_name=prev_invoice.display_name,
                                    event_id=cancel_event.id,
                                )
                            )
                        )
                    elif prev_invoice.state == "cancel":
                        self.message_post(
                            body=Markup(
                                self.env._(
                                    "This is a corrective invoice which is supposed to "
                                    "replace invoice "
                                    "<a href=# data-oe-model=account.move "
                                    "data-oe-id=%(prev_invoice_id)s>"
                                    "%(prev_invoice_name)s</a> "
                                    "and this vendor bill is already cancelled.",
                                    prev_invoice_id=prev_invoice.id,
                                    prev_invoice_name=prev_invoice.display_name,
                                )
                            )
                        )
                    elif prev_invoice.state == "posted":
                        self.message_post(
                            body=Markup(
                                self.env._(
                                    "This is a <strong>corrective invoice</strong> "
                                    "which is supposed to replace invoice "
                                    "<a href=# data-oe-model=account.move "
                                    "data-oe-id=%(prev_invoice_id)s>"
                                    "%(prev_invoice_name)s</a> "
                                    "but this vendor bill is posted.",
                                    prev_invoice_id=prev_invoice.id,
                                    prev_invoice_name=prev_invoice.display_name,
                                )
                            )
                        )

                else:
                    msg = (
                        f"Vendor bill {self.display_name} (ID {self.id}) is "
                        f"a corrective invoice but no vendor bill was found "
                        f"in odoo with domain {domain}"
                    )
                    log_obj._info_log(result, msg)
                    self.message_post(
                        body=Markup(
                            self.env._(
                                "This is a <strong>corrective invoice</strong> "
                                "which is supposed to "
                                "replace invoice number "
                                "<strong>%(prev_invoice_number)s</strong>, "
                                "but no vendor bill was found in Odoo "
                                "for the same vendor with that reference.",
                                prev_invoice_number=prev_invoice_number,
                            )
                        )
                    )
