# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import logging
import time
import traceback
from pprint import pformat

from markupsafe import Markup
from stdnum.fr.siren import is_valid as siren_is_valid
from stdnum.fr.siren import to_tva as siren_to_vat
from stdnum.fr.siret import is_valid as siret_is_valid

from odoo import Command, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.binary import BinaryBytes
from odoo.tools.misc import format_date

from .res_partner import SUPERPDP_SANDBOX_SIREN

logger = logging.getLogger(__name__)

try:
    from pyfrctc import (
        generate_cdar,
        get_flow,
        get_flow_metadata_parsed,
        parse_cdar_from_raw,
        parse_cdar_raw,
        send_flow_parsed,
    )
except (OSError, ImportError) as err:
    logger.debug("Cannot import pyfrctc. Error details below.")
    logger.debug(err)
try:
    from facturx import get_data_dict_copy_for_logs
except (OSError, ImportError) as err:
    logger.debug("Cannot import facturx. Error details below.")
    logger.debug(err)


class FrEinvoicingFlow(models.Model):
    _name = "fr.einvoicing.flow"
    _description = "France eInvoicing Flows"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"

    # On this object, we decided to use several selection fields
    # that are directly mapped to the fields of the AFNOR flow:
    # the keys of these selection fields are the keys in the AFNOR spec
    # (that's why keys start with an upper letter)
    # I don't usually do that, but I think it's the best option for such
    # a technical object that users won't use much
    identifier = fields.Char(readonly=True, tracking=True)  # flowId
    company_id = fields.Many2one(
        "res.company", ondelete="cascade", required=True, readonly=True
    )
    direction = fields.Selection(
        [  # flowDirection
            ("in", "In"),
            ("out", "Out"),
        ],
        required=True,
        readonly=True,
    )
    type = fields.Selection(
        [  # flowType
            ("CustomerInvoice", "Customer Invoice/Refund"),
            ("SupplierInvoice", "Supplier Invoice/Refund"),
            ("CustomerInvoiceLC", "Life Cycle for Customer Invoice/Refund"),
            ("SupplierInvoiceLC", "Life Cycle for Supplier Invoice/Refund"),
            (
                "StateCustomerInvoiceLC",
                "Life Cycle for Customer Invoice/Refund to PPF",
            ),
            (
                "StateSupplierInvoiceLC",
                "Life Cycle for Supplier Invoice/Refund to PPF",
            ),
            (
                "AggregatedCustomerTransactionReport",
                "E-reporting Aggregated B2C Sales (flow 10.3)",
            ),
            (
                "UnitaryCustomerTransactionReport",
                "E-reporting Individual B2Bi Sales or B2C Sales (flow 10.1)",
            ),
            ("AggregatedCustomerPaymentReport", "E-reporting B2C payments (flow 10.4)"),
            (
                "UnitaryCustomerPaymentReport",
                "E-reporting of payments (flow 10.2)",
            ),
            (
                "UnitarySupplierTransactionReport",
                "E-reporting of B2Bi Purchases (flow 10.1)",
            ),
            ("MultiFlowReport", "eReporting with at least 2 flow types"),
            ("StateCustomerInvoice", "Customer Invoice/Refund to PPF"),
            ("StateSupplierInvoice", "Supplier Invoice/Refund to PPF"),
            ("StateTransactionReport", "Transaction Report to PPF"),
            ("StateTransactionReportLC", "Life Cycle Transaction Report to PPF"),
            ("StatePaymentReport", "Payment Report to PPF"),
            ("StatePaymentReportLC", "Life Cycle for Payment Report to PPF"),
            ("Undefined", "Undefined"),
        ],
        readonly=True,
    )
    syntax = fields.Selection(
        [  # flowSyntax
            ("CII", "Cross Industry Invoice (CII)"),
            ("UBL", "Universal Business Language (UBL)"),
            ("Factur-X", "Factur-X"),
            ("CDAR", "Cross Domain Acknowledgement and Response (CDAR)"),
            ("FRR", "eReporting"),
        ],
        readonly=True,
    )
    invoice_format = fields.Selection(
        [
            ("facturx", "Factur-X"),
            ("ubl_pdf", "UBL XML with embedded PDF file"),
            ("ubl", "UBL XML"),
            ("cii_pdf", "CII XML with embedded PDF file"),
            ("cii", "CII XML"),
        ],
        readonly=True,
    )  # Now used both for in and out invoice flows
    in_invoice_scenario = fields.Selection(
        [
            ("created", "Vendor Bill Created"),
            ("matched", "Matched an Existing Vendor Bill"),
        ],
        string="Invoice Scenario",
        readonly=True,
    )
    profile = fields.Selection(
        [  # flowProfile
            ("Basic", "Basic"),
            ("CIUS", "CIUS"),
            ("Extended-CTC-FR", "Extended-CTC-FR"),
            ("Undefined", "Undefined"),
        ],
        readonly=True,
    )
    processing_rule = fields.Selection(
        [
            ("B2B", "B2B Invoicing"),
            ("B2BInt", "International B2B e-Reporting"),
            ("B2C", "B2C e-Reporting"),
            ("B2G", "B2G Invoicing"),
            ("B2GInt", "International B2G"),  # ??
            ("OutOfScope", "Out of scope (not regulated flow)"),
            ("B2GOutOfScope", "B2G Out of scope"),
            ("ArchiveOnly", "Archive only, no transmission"),
            ("NotApplicable", "Not Applicable"),
            (
                "Undefined",
                "Not yet defined when in Pending state or unable to define "
                "when in Error state",
            ),
        ],
        readonly=True,
    )
    submitted_at = fields.Datetime(readonly=True)  # SubmittedAt
    updated_at = fields.Datetime(
        readonly=True, help="Last update of the flow"
    )  # UpdatedAt
    file_bin = fields.Binary(string="File", readonly=True)
    filename = fields.Char(readonly=True)
    state = fields.Selection(
        [
            ("created", "Created"),  # in + out
            ("generated", "Generated"),  # out
            ("downloaded", "Downloaded"),  # in
            ("sent", "Sent"),  # out
            ("done", "Done"),  # in + out
            ("error", "Error"),  # in + out
            ("ap_unknown", "AP Unknown State"),  # out
            ("cancel", "Cancelled"),  # manual, in + out
        ],
        default="created",
        readonly=True,
        required=True,
        tracking=True,
    )
    ap_error_details = fields.Text(string="Errors reported by AP", readonly=True)
    odoo_error_details = fields.Text(string="Odoo Errors", readonly=True)
    cancel_comment = fields.Text(string="Cancel Justification", readonly=True)
    move_ids = fields.One2many(
        "account.move", "fr_einvoicing_flow_id", string="Invoices", readonly=True
    )
    move_id = fields.Many2one(
        "account.move", compute="_compute_move_event", store=True, string="Invoice"
    )
    move_invoice_date = fields.Date(related="move_id.invoice_date")
    move_state = fields.Selection(related="move_id.state")
    event_ids = fields.One2many(
        "fr.einvoicing.event", "flow_id", readonly=True, string="Events"
    )
    event_id = fields.Many2one(
        "fr.einvoicing.event", compute="_compute_move_event", store=True
    )
    partner_id = fields.Many2one(
        "res.partner", compute="_compute_move_event", store=True
    )
    event_date = fields.Date(related="event_id.date")
    auto_internal_move_id = fields.Many2one(
        "account.move", string="Auto-generated Internal Refund/Invoice", readonly=True
    )
    fr_directory_line_peppol_status = fields.Selection(
        "_fr_directory_line_peppol_status_selection",
        readonly=True,
        string="PEPPOL Status of Directory Line",
        help="PEPPOL status of directory line when flow is sent to the AP",
    )
    data_dict_txt = fields.Text(readonly=True, string="Text Data Map")
    # state côté PA / côté Odoo ?
    # initial M2M
    # O2M

    _identifier_company_uniq = models.UniqueIndex(
        "(company_id, identifier)",
        "This flow identifier already exists in this company.",
    )

    @api.model
    def _fr_directory_line_peppol_status_selection(self):
        return self.env["fr.directory.line"]._peppol_status_selection()

    @api.depends("identifier", "state", "syntax")
    def _compute_display_name(self):
        state2label = dict(self._fields["state"]._description_selection(self.env))
        for flow in self:
            name = flow.identifier
            if not name:
                name = self.env._("ID %s", flow.id)
            if flow.syntax:
                name = f"{name} {flow.syntax}"
            if flow.state:
                name = f"{name} ({state2label.get(flow.state)})"
            flow.display_name = name

    @api.depends("move_ids", "move_ids.commercial_partner_id", "event_ids")
    def _compute_move_event(self):
        for flow in self:
            move_id = event_id = partner_id = False
            if flow.move_ids and len(flow.move_ids) == 1:
                move = flow.move_ids
                move_id = move.id
                partner_id = move.commercial_partner_id.id or False
            elif flow.event_ids and len(flow.event_ids) == 1:
                event = flow.event_ids
                event_id = event.id
                partner_id = event.move_id.commercial_partner_id
            flow.move_id = move_id
            flow.event_id = event_id
            flow.partner_id = partner_id

    @api.depends("event_ids")
    def _compute_event_id(self):
        for flow in self:
            flow.event_id = flow.event_ids

    def write(self, vals):
        self._common_update_data_dict(vals)
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._common_update_data_dict(vals)
        return super().create(vals_list)

    @api.model
    def _common_update_data_dict(self, vals):
        if "data_dict" in vals:
            if isinstance(vals["data_dict"], dict):
                # for txt, I used pformat() instead of json.dumps to have
                # a nice display of accented chararacters
                log_data_dict = get_data_dict_copy_for_logs(vals["data_dict"])
                vals["data_dict_txt"] = pformat(log_data_dict)
            else:
                vals["data_dict_txt"] = False
            vals.pop("data_dict")

    def generate_button(self):
        log_obj = self.env["fr.einvoicing.log"]
        company = self[0].company_id
        result = {
            "log_type": "flow_generate",
            "log_origin": "Generate File button",
            "company_id": company.id,
            "logs": [],
            "updated_count": 0,
        }
        msg = self.env._(
            "File generation requested on %(count)s flow(s) IDs %(ids)s",
            count=len(self),
            ids=self.ids,
        )
        log_obj._info_log(result, msg)
        for flow in self:
            assert flow.company_id == company
            flow._generate(result)
        return self._create_log_prepare_notif_action(
            result,
            self.env._("%(count)s flow file(s) successfully generated."),
            self.env._("No flow file generated."),
            self.env._(
                "%(count)s flow file(s) failed to be generated: see logs for error."
            ),
        )

    def _generate(self, result):
        self.ensure_one()
        log_obj = self.env["fr.einvoicing.log"]
        move_obj = self.env["account.move"]
        if self.direction != "out":
            msg = self.env._(
                "Skipping generation of flow %(flow)s ID %(flow_id)s "
                "because its direction is %(direction)s",
                flow=self.display_name,
                flow_id=self.id,
                direction=self.direction,
            )
            log_obj._info_log(result, msg)
            return
        if self.state != "created":
            msg = self.env._(
                "Skipping generation of flow %(flow)s ID %(flow_id)s "
                "because its state is '%(state)s' and not 'created'",
                flow=self.display_name,
                flow_id=self.id,
                state=self.state,
            )
            log_obj._info_log(result, msg)
            return
        if self.file_bin:
            msg = self.env._(
                "Skipping flow %(flow)s ID %(flow_id)s because there is "
                "already an attached file",
                flow=self.display_name,
                flow_id=self.id,
            )
            log_obj._warning_log(result, msg)
            return
        data_dict = None
        if self.event_ids:
            assert len(self.event_ids) == 1
            event = self.event_ids
            saxon_server_config = move_obj._get_saxon_server_config()
            try:
                data_dict = event._prepare_xml_data()
                file_bin = generate_cdar(
                    data_dict,
                    check_schematron=True,
                    saxon_server_url=saxon_server_config["saxon_server_url"],
                )
            except Exception as err:
                msg = self.env._(
                    "Error in the generation of CDAR file for flow %(flow)s"
                    " ID %(flow_id)s: %(error)s",
                    flow=self.display_name,
                    flow_id=self.id,
                    error=err,
                )
                log_obj._error_log(result, msg)
                vals = {
                    "state": "error",
                    "odoo_error_details": str(err),
                    "data_dict": data_dict,
                }
                self.sudo().write(vals)
                return
            filename_suffix = ""
            if event.move_id.state == "posted":
                filename_suffix = f"_{event.move_id.name.replace('/', '_')}"
            filename = f"cdar_{event.status}{filename_suffix}.xml"
        elif self.move_ids:
            assert len(self.move_ids) == 1
            move = self.move_ids
            if self.syntax in ("Factur-X", "UBL", "CII"):
                filename = move._prepare_en16931_filename(self.invoice_format)
                try:
                    file_bin, data_dict = move._get_en16931_invoice_bin(
                        self.invoice_format
                    )
                except Exception as err:
                    msg = self.env._(
                        "Error in the generation of the %(syntax)s file for"
                        " flow %(flow)s ID %(flow_id)s: %(error)s",
                        syntax=self.syntax,
                        flow=self.display_name,
                        flow_id=self.id,
                        error=err,
                    )
                    log_obj._error_log(result, msg)
                    vals = {"state": "error", "odoo_error_details": str(err)}
                    self.sudo().write(vals)
                    return
            else:
                raise ValueError(
                    f"Syntax '{self.syntax}' is not applicable for invoices"
                )
        else:
            raise UserError(
                self.env._(
                    "A flow should be linked either to an invoice or to an event. "
                    "This should never happen."
                )
            )
        vals = {
            "state": "generated",
            "file_bin": BinaryBytes(file_bin, filename=filename),
            "filename": filename,
            "data_dict": data_dict,
        }
        self.sudo().write(vals)
        msg = self.env._(
            "Flow %(flow)s ID %(flow_id)s successfully generated in syntax %(syntax)s",
            flow=self.display_name,
            flow_id=self.id,
            syntax=self.syntax,
        )
        log_obj._info_log(result, msg)
        if "updated_count" in result:
            result["updated_count"] += 1

    def send_button(self):
        """For multiple flows, but all from the same company"""
        # we can't raise an error here in the loop because,
        # if an invoice has been sent, the write should not be rolled-backed
        company = self[0].company_id
        session = company._fr_ctc_get_session()
        result = {
            "log_type": "flow_send",
            "log_origin": "Send button",
            "company_id": company.id,
            "logs": [],
            "updated_count": 0,
        }
        msg = self.env._(
            "Send requested on %(count)s flow(s) IDs %(ids)s",
            count=len(self),
            ids=self.ids,
        )
        self.env["fr.einvoicing.log"]._info_log(result, msg)
        for flow in self:
            assert flow.company_id == company
            flow._send(session, result)
        return self._create_log_prepare_notif_action(
            result,
            self.env._("%(count)s flow(s) successfully sent."),
            self.env._("No flow sent."),
            self.env._("%(count)s flow(s) failed to be sent: see logs for error."),
        )

    def _create_log_prepare_notif_action(
        self, result, success_msg, no_msg, failure_msg
    ):
        log = self.env["fr.einvoicing.log"]._create_log(result)
        msg_list = []
        notif_type = "success"
        # we don't display the logs in the notification pop-up itself because they are
        # not translated. We just invite users to have a look at the logs
        if result["updated_count"]:
            msg_list.append(success_msg % {"count": result["updated_count"]})
        else:
            msg_list.append(no_msg)
        if result["warning_count"]:
            notif_type = "warning"
            msg_list.append(
                self.env._("%(count)s warning(s).", count=result["warning_count"])
            )
        if result["error_count"]:
            notif_type = "danger"
            msg_list.append(failure_msg % {"count": result["error_count"]})

        action = {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": notif_type,
                "title": " ".join(msg_list),
                "next": {  # refresh data on current page
                    "type": "ir.actions.client",
                    "tag": "soft_reload",
                },
            },
        }
        if notif_type != "success":
            action["params"].update(
                {
                    "sticky": True,
                    "message": "%s",  # %s is needed to make "links" works
                    "links": [
                        {
                            "label": self.env._("Display Log"),
                            "url": f"/odoo/fr-einvoicing-log/{log.id}",
                        }
                    ],
                }
            )
        return action

    def _send(self, session, result):
        self.ensure_one()
        log_obj = self.env["fr.einvoicing.log"]
        if self.direction != "out":
            msg = self.env._(
                "Skip sending of flow %(flow)s because its direction is %(direction)s",
                flow=self.display_name,
                direction=self.direction,
            )
            log_obj._info_log(result, msg)
            return
        if self.state != "generated":
            msg = self.env._(
                "Skip sending of flow %(flow)s because its state is "
                "'%(state)s' and not 'generated'",
                flow=self.display_name,
                state=self.state,
            )
            log_obj._info_log(result, msg)
            return
        if not self.file_bin:
            msg = self.env._(
                "Skip sending of flow %(flow)s because there is no attached file",
                flow=self.display_name,
            )
            log_obj._warning_log(result, msg)
            return
        if not self.filename:
            msg = self.env._(
                "Skip sending of flow %(flow)s because the filename is not set",
                flow=self.display_name,
            )
            log_obj._warning_log(result, msg)
            return
        if not self.syntax:
            msg = self.env._(
                "Skip sending of flow %(flow)s because the syntax is not set",
                flow=self.display_name,
            )
            log_obj._warning_log(result, msg)
            return
        if not self.processing_rule:
            msg = self.env._(
                "Skip sending of flow %(flow)s because the processing rule is not set",
                flow=self.display_name,
            )
            log_obj._warning_log(result, msg)
            return
        if self.identifier:
            msg = self.env._(
                "Skip sending of flow %(flow)s because it already has an "
                "identifier, which means it has already been sent",
                flow=self.display_name,
            )
            log_obj._warning_log(result, msg)
            return
        if self.move_id and self.move_id.invoice_date > fields.Date.context_today(self):
            msg = self.env._(
                "Skip sending of flow %(flow)s because the related invoice "
                "%(invoice)s is dated in the future (%(invoice_date)s)",
                flow=self.display_name,
                invoice=self.move_id.display_name,
                invoice_date=format_date(self.env, self.move_id.invoice_date),
            )
            log_obj._warning_log(result, msg)
            return
        file_bin = self.file_bin.content
        try:
            res = send_flow_parsed(
                session, file_bin, self.filename, self.syntax, self.processing_rule
            )
        except Exception as err:
            msg = self.env._(
                "Error while sending flow %(flow)s ID %(flow_id)s: %(error)s",
                flow=self.display_name,
                flow_id=self.id,
                error=err,
            )
            log_obj._error_log(result, msg)
            flow_vals = {"odoo_error_details": str(err)}
            self.sudo().write(flow_vals)
            return
        fr_dir_line_peppol_status = False
        if self.move_id:
            fr_dir_line_peppol_status = self.move_id.fr_directory_line_id.peppol_status
        elif self.event_id:
            fr_dir_line_peppol_status = (
                self.event_id.move_id
                and self.event_id.move_id.fr_directory_line_id.peppol_status
            )
        # from pprint import pprint
        # pprint(res)
        # { 'flowId': 'i_45425',
        #   'flowSyntax': 'Factur-X',
        #    'submittedAt': '2026-04-30T13:10:47.360918Z'}
        flow_vals = {
            "identifier": res.get("flowId"),
            "submitted_at": res.get("submitted_at"),
            "updated_at": res.get("submitted_at"),
            "state": "sent",
            "odoo_error_details": False,
            "fr_directory_line_peppol_status": fr_dir_line_peppol_status,
        }
        self.sudo().write(flow_vals)
        msg = self.env._(
            "Flow %(flow)s ID %(flow_id)s successfully sent",
            flow=self.display_name,
            flow_id=self.id,
        )
        log_obj._info_log(result, msg)
        if "updated_count" in result:
            result["updated_count"] += 1
        if self.move_ids:
            self.move_ids.filtered(lambda x: not x.is_move_sent).sudo().write(
                {"is_move_sent": True}
            )

    def download_button(self):
        log_obj = self.env["fr.einvoicing.log"]
        company = self[0].company_id
        session = company._fr_ctc_get_session()
        result = {
            "log_type": "flow_download",
            "log_origin": "Download button",
            "company_id": company.id,
            "logs": [],
            "updated_count": 0,
        }
        msg = self.env._(
            "Download requested on %(count)s flow(s) IDs %(ids)s",
            count=len(self),
            ids=self.ids,
        )
        log_obj._info_log(result, msg)
        for flow in self:
            assert flow.company_id == company
            flow._download(session, result)

        return self._create_log_prepare_notif_action(
            result,
            self.env._("%(count)s flow(s) successfully downloaded."),
            self.env._("No flow downloaded."),
            self.env._(
                "%(count)s flow(s) failed to be downloaded: see logs for error."
            ),
        )

    def _download(self, session, result):
        self.ensure_one()
        log_obj = self.env["fr.einvoicing.log"]
        if self.direction != "in":
            msg = self.env._(
                "No download for flow %(flow)s ID %(flow_id)s because its "
                "direction is %(direction)s",
                flow=self.display_name,
                flow_id=self.id,
                direction=self.direction,
            )
            log_obj._info_log(result, msg)
            return
        if self.state != "created":
            msg = self.env._(
                "No download for flow %(flow)s ID %(flow_id)s because its "
                "state is '%(state)s' and not 'created'",
                flow=self.display_name,
                flow_id=self.id,
                state=self.state,
            )
            log_obj._info_log(result, msg)
            return
        if not self.identifier:
            msg = self.env._(
                "Missing identifier on flow %(flow)s ID %(flow_id)s: no download",
                flow=self.display_name,
                flow_id=self.id,
            )
            log_obj._warning_log(result, msg)
            return
        try:
            file_bin = get_flow(session, self.identifier, doc_type="Original")
        except Exception as err:
            msg = self.env._(
                "Failed to download flow %(flow)s ID %(flow_id)s. Error: %(error)s",
                flow=self.display_name,
                flow_id=self.id,
                error=err,
            )
            log_obj._error_log(result, msg)
            return
        if self.syntax == "Factur-X":
            filename = f"{self.identifier}.pdf"
        else:
            filename = f"{self.identifier}.xml"
        self.sudo().write(
            {
                "file_bin": BinaryBytes(file_bin, filename=filename),
                "filename": filename,
                "state": "downloaded",
            }
        )
        msg = self.env._(
            "Successful download of flow %(flow)s: file %(filename)s saved",
            flow=self.display_name,
            filename=filename,
        )
        log_obj._info_log(result, msg)
        if "updated_count" in result:
            result["updated_count"] += 1

    def process_button(self):
        log_obj = self.env["fr.einvoicing.log"]
        company = self[0].company_id
        result = {
            "log_type": "flow_process",
            "log_origin": "Process button",
            "company_id": company.id,
            "logs": [],
            "updated_count": 0,
        }
        msg = self.env._(
            "Processing requested on %(count)s flow(s) IDs %(ids)s",
            count=len(self),
            ids=self.ids,
        )
        log_obj._info_log(result, msg)
        for flow in self:
            assert flow.company_id == company
            flow._process(result)
        return self._create_log_prepare_notif_action(
            result,
            self.env._("%(count)s flow(s) successfully processed."),
            self.env._("No flow processed."),
            self.env._("%(count)s flow(s) failed to be processed: see logs for error."),
        )

    def _import_supplier_invoice(self, result):
        """Method inherited in l10n_fr_einvoicing_import
        If you don't want to use the OCA module account_invoice_import, you can develop
        an alternative to l10n_fr_einvoicing_import and inherit this method"""
        self.ensure_one()
        invoice = False
        flow_vals = {}
        return (invoice, flow_vals)

    def _process(self, result):  # noqa: C901
        self.ensure_one()
        log_obj = self.env["fr.einvoicing.log"]
        if self.direction != "in":
            msg = self.env._(
                "Skipping flow %(flow)s ID %(flow_id)s because its "
                "direction is %(direction)s",
                flow=self.display_name,
                flow_id=self.id,
                direction=self.direction,
            )
            log_obj._info_log(result, msg)
            return
        if self.state != "downloaded":
            msg = self.env._(
                "Skipping flow %(flow)s ID %(flow_id)s because its state is"
                " '%(state)s' and not 'downloaded'",
                flow=self.display_name,
                flow_id=self.id,
                state=self.state,
            )
            log_obj._info_log(result, msg)
            return
        if not self.file_bin:
            msg = self.env._(
                "Skipping flow %(flow)s ID %(flow_id)s because there is no "
                "file attached",
                flow=self.display_name,
                flow_id=self.id,
            )
            log_obj._warning_log(result, msg)
            return
        msg = self.env._(
            "Start to process flow %(flow)s ID %(flow_id)s type %(type)s",
            flow=self.display_name,
            flow_id=self.id,
            type=self.type,
        )
        log_obj._info_log(result, msg)
        if self.type == "SupplierInvoice":
            move = error = backtrace_str = None
            flow_vals = {}
            try:
                # savepoint: on failure, we don't want to leave in the database a
                # partial invoice. The creation can raise AFTER the INSERT (for example
                # on the 'Incompatible companies on records' constraint) and, since the
                # exception is catched here, the transaction is not rolled back.
                # Don't replace it by a cr.rollback() in the except: that would rollback
                # the whole transaction of the job
                with self.env.cr.savepoint():
                    move, flow_vals = self._import_supplier_invoice(result)
            except UserError as err:
                error = str(err)
                msg = self.env._(
                    "Error in the creation of the supplier invoice/refund "
                    "from flow %(flow)s ID %(flow_id)s: %(error)s",
                    flow=self.display_name,
                    flow_id=self.id,
                    error=error,
                )
                log_obj._warning_log(result, msg)
            except Exception as err:
                error = str(err)
                backtrace_str = traceback.format_exc()
                msg = self.env._(
                    "Crash in the creation of the supplier invoice/refund "
                    "from flow %(flow)s ID %(flow_id)s: %(error)s",
                    flow=self.display_name,
                    flow_id=self.id,
                    error=error,
                )
                log_obj._warning_log(result, msg)
            if move:
                flow_vals.update({"state": "done"})
                if "updated_count" in result:
                    result["updated_count"] += 1
                move._fr_ctc_in_invoice_import_post_process(flow_vals, result)
            else:
                if backtrace_str:
                    err_details = (
                        f"Odoo crashed while trying to create the supplier "
                        f"invoice/refund.\n----- Backtrace -----\n{backtrace_str}"
                    )
                else:
                    err_details = (
                        f"Odoo raised the following error during the creation of the "
                        f"supplier invoice/refund: {error}"
                    )
                flow_vals.update(
                    {
                        "state": "error",
                        "odoo_error_details": err_details,
                    }
                )
                msg = self.env._(
                    "Odoo failed to create the supplier invoice/refund. "
                    "Flow %(flow)s ID %(flow_id)s set to error state.",
                    flow=self.display_name,
                    flow_id=self.id,
                )
                log_obj._warning_log(result, msg)
            self.sudo().write(flow_vals)

        elif self.type in (
            "CustomerInvoiceLC",
            "SupplierInvoiceLC",
            "StateCustomerInvoiceLC",
            "StateSupplierInvoiceLC",
        ):
            # We could imagine that the LC flow can arrive BEFORE invoice flow
            # but I have never seen it so far, so probably PA is giving
            # us the flows in an order where invoices arrives before all
            # its LC
            event_dict = None
            try:
                xml_bytes = self.file_bin.content
                data_dict = parse_cdar_raw(xml_bytes)
                event_dict = parse_cdar_from_raw(data_dict)
                logger.debug(
                    "Successful parsing of CDAR XML: event_dict=%s", event_dict
                )
            except Exception as err:
                msg = self.env._(
                    "Error in the parsing of the CDAR XML file from flow "
                    "%(flow)s ID %(flow_id)s: %(error)s",
                    flow=self.display_name,
                    flow_id=self.id,
                    error=err,
                )
                log_obj._warning_log(result, msg)
                flow_vals = {
                    "state": "error",
                    "odoo_error_details": str(err),
                }
            if event_dict:
                flow_vals = {"data_dict": data_dict}
                move = self._match_invoice_from_event(event_dict, result)
                if move:
                    event = self._create_event(event_dict, move)
                    flow_vals["state"] = "done"
                    if (
                        event.status in ("refused", "rejected")
                        and self.company_id.fr_ctc_auto_reverse
                    ):
                        try:
                            flow_vals["auto_internal_move_id"] = (
                                self._auto_reverse_invoice(event, result)
                            )
                        except Exception as err:
                            msg = self.env._(
                                "Auto-reverse triggered by event %(event)s "
                                "ID %(event_id)s failed. Error: %(error)s",
                                event=event.display_name,
                                event_id=event.id,
                                error=str(err),
                            )
                            log_obj._warning_log(result, msg)

                    if "updated_count" in result:
                        result["updated_count"] += 1
                else:
                    if self.type in ("CustomerInvoiceLC", "StateCustomerInvoiceLC"):
                        inv_type_label = "customer invoice/refund"
                    elif self.type in ("SupplierInvoiceLC", "StateSupplierInvoiceLC"):
                        inv_type_label = "supplier invoice/refund"
                    err_details = (
                        f"No {inv_type_label} found with number "
                        f"{event_dict['invoice_number']}"
                    )
                    flow_vals.update(
                        {
                            "state": "error",
                            "odoo_error_details": err_details,
                        }
                    )
            self.sudo().write(flow_vals)

    def _match_invoice_from_event(self, event_dict, result):
        self.ensure_one()
        assert self.type in (
            "CustomerInvoiceLC",
            "SupplierInvoiceLC",
            "StateCustomerInvoiceLC",
            "StateSupplierInvoiceLC",
        )
        domain = move = None
        if self.type in ("CustomerInvoiceLC", "StateCustomerInvoiceLC"):
            domain = [
                ("name", "=", event_dict["invoice_number"]),
                ("company_id", "=", self.company_id.id),
                ("move_type", "in", ("out_invoice", "out_refund")),
            ]
        elif self.type in ("SupplierInvoiceLC", "StateSupplierInvoiceLC"):
            partner = self._match_partner_from_event(event_dict, result)
            if partner:
                domain = [
                    ("ref", "=", event_dict["invoice_number"]),
                    ("company_id", "=", self.company_id.id),
                    ("move_type", "in", ("in_invoice", "in_refund")),
                    ("commercial_partner_id", "=", partner.id),
                ]
            else:
                # if the event is linked to a draft supplier invoice
                # that didn't match any partner, we want to try to
                # match it anyway. It is not perfect because we only
                # use "ref" to match it but the probability to have
                # several vendor bills from different partners with the
                # same invoice number (among the draft vendor bills
                # imported from AP that are not linked to a partner) is
                # pretty low
                domain = [
                    ("ref", "=", event_dict["invoice_number"]),
                    ("company_id", "=", self.company_id.id),
                    ("move_type", "in", ("in_invoice", "in_refund")),
                    ("partner_id", "=", False),
                    ("state", "=", "draft"),
                    ("fr_einvoicing_flow_id", "!=", False),
                ]
        if domain:
            move = self.env["account.move"].search(domain, limit=1)
            if not move:
                logger.warning("No invoice found with domain %s", domain)
        return move

    def _match_partner_from_event(self, event_dict, result):
        log_obj = self.env["fr.einvoicing.log"]
        partner = None
        invoice_issuer = event_dict.get("invoice_issuer")
        if invoice_issuer:
            base_domain = [
                ("parent_id", "=", False),
                ("company_id", "in", (False, self.company_id.id)),
            ]
            if invoice_issuer.get("0009"):
                siret = invoice_issuer["0009"].replace(" ", "")
                if not siret_is_valid(siret):
                    msg = self.env._(
                        "SIRET %(siret)s written in event file is invalid",
                        siret=siret,
                    )
                    log_obj._warning_log(result, msg)
                else:
                    partner = self.env["res.partner"].search(
                        base_domain + [("siret", "=", siret)], limit=1
                    )
                    if partner:
                        msg = self.env._(
                            "Partner %(partner)s ID %(partner_id)s found "
                            "with SIRET %(siret)s",
                            partner=partner.display_name,
                            partner_id=partner.id,
                            siret=siret,
                        )
                        log_obj._info_log(result, msg)
            siren = False
            if not partner and invoice_issuer.get("0002"):
                siren = invoice_issuer["0002"].replace(" ", "")
                if not siren_is_valid(siren) and siren not in SUPERPDP_SANDBOX_SIREN:
                    msg = self.env._(
                        "SIREN %(siren)s written in event file is invalid.",
                        siren=siren,
                    )
                    log_obj._warning_log(result, msg)
                else:
                    partner = self.env["res.partner"].search(
                        base_domain + [("l10n_fr_siren", "=", siren)], limit=1
                    )
                    if partner:
                        msg = self.env._(
                            "Partner %(partner)s ID %(partner_id)s found "
                            "with SIREN %(siren)s",
                            partner=partner.display_name,
                            partner_id=partner.id,
                            siren=siren,
                        )
                        log_obj._info_log(result, msg)
                    else:
                        # French VAT number computed from SIREN
                        vat = f"FR{siren_to_vat(siren)}"
                        partner = self.env["res.partner"].search(
                            base_domain + [("vat", "=", vat)], limit=1
                        )
                        if partner:
                            msg = self.env._(
                                "Partner %(partner)s ID %(partner_id)s "
                                "found with VAT %(vat)s computed from SIREN"
                                " %(siren)s",
                                partner=partner.display_name,
                                partner_id=partner.id,
                                vat=vat,
                                siren=siren,
                            )
                            log_obj._info_log(result, msg)
            if not partner:
                msg = self.env._(
                    "No partner found with SIREN %(siren)s",
                    siren=siren,
                )
                log_obj._warning_log(result, msg)
        return partner

    def _create_event(self, event_dict, move):
        event_vals = self._prepare_event(event_dict, move)
        event = self.env["fr.einvoicing.event"].sudo().create(event_vals)
        users = move._fr_ctc_activity_warning_event_users(event)
        if users:
            mail_activity_common_vals = move._fr_ctc_prepare_activity_warning_event(
                event
            )
            for user in users:
                mail_activity_vals = dict(mail_activity_common_vals, user_id=user.id)
                activity = self.env["mail.activity"].sudo().create(mail_activity_vals)
                logger.info(
                    "Mail activity ID %d created for user %s",
                    activity.id,
                    user.display_name,
                )
        if event.attachment_ids:
            href_attachs = []
            for event_attach in event.attachment_ids:
                attach = self.env["ir.attachment"].create(
                    {
                        "name": event_attach.name,
                        "raw": BinaryBytes(event_attach.raw.content),
                        "res_model": "account.move",
                        "res_id": move.id,
                        "company_id": self.company_id.id,
                    }
                )
                href_attachs.append(
                    f"<a href=# data-oe-model=ir.attachment "
                    f"data-oe-id={attach.id}>{attach.name}</a>"
                )
            move.sudo().message_post(
                body=Markup(
                    self.env._(
                        "%(attach_count)s attachment(s) added by received "
                        "event <a href=# data-oe-model=fr.einvoicing.event "
                        "data-oe-id=%(event_id)s>%(event_dname)s</a>: "
                        "%(attach_list)s",
                        attach_count=len(href_attachs),
                        event_id=event.id,
                        event_dname=event.display_name,
                        attach_list=", ".join(href_attachs),
                    )
                )
            )
        return event

    def _auto_reverse_invoice(self, event, result):
        move = event.move_id
        log_obj = self.env["fr.einvoicing.log"]
        if not move.is_sale_document():
            msg = self.env._(
                "No auto-reversal because invoice %(invoice)s ID "
                "%(invoice_id)s is not a sale document",
                invoice=move.display_name,
                invoice_id=move.id,
            )
            log_obj._warning_log(result, msg)
            return False
        elif move.state != "posted":
            msg = self.env._(
                "No auto-reversal because invoice %(invoice)s ID "
                "%(invoice_id)s has state=%(state)s",
                invoice=move.display_name,
                invoice_id=move.id,
                state=move.state,
            )
            log_obj._warning_log(result, msg)
            return False
        if move.reversal_move_ids:
            msg = self.env._(
                "No auto-reversal because invoice %(invoice)s ID "
                "%(invoice_id)s has already been reversed",
                invoice=move.display_name,
                invoice_id=move.id,
            )
            log_obj._warning_log(result, msg)
            return False
        if move.reversed_entry_id:
            msg = self.env._(
                "No auto-reversal because invoice %(invoice)s ID "
                "%(invoice_id)s is already a reverse of move "
                "%(reversed_invoice)s.",
                invoice=move.display_name,
                invoice_id=move.id,
                reversed_invoice=move.reversed_entry_id.display_name,
            )
            log_obj._warning_log(result, msg)
            return False
        lang = move.partner_id.lang
        status_label = dict(
            event._fields["status"]._description_selection(
                self.with_context(lang=lang).env
            )
        ).get(event.status)
        default_reverse_vals = {
            "fr_einvoicing_internal": True,
            "invoice_origin": self.env._(
                "Auto-reverse on %(status)s event", status=status_label
            ),
            "ref": self.with_context(lang=lang).env._(
                "Reversal of %(move)s following %(status)s event",
                status=status_label,
                move=move.display_name,
            ),
        }
        reversed_move = move._reverse_moves([default_reverse_vals], cancel=True)
        reversed_move.message_post(
            body=Markup(
                self.env._(
                    "Auto-created because the option "
                    "<strong>Auto Reverse Invoice if Refused/Rejected</strong> "
                    "is enabled and event "
                    "<a href=# data-oe-model=fr.einvoicing.event "
                    "data-oe-id=%(event_id)s>%(event)s</a> has been received on "
                    "<a href=# data-oe-model=account.move "
                    "data-oe-id=%(move_id)s>%(move)s</a>.",
                    event_id=event.id,
                    event=event.display_name,
                    move_id=move.id,
                    move=move.display_name,
                )
            )
        )
        move.message_post(
            body=Markup(
                self.env._(
                    "Auto-reversed by "
                    "<a href=# data-oe-model=account.move "
                    "data-oe-id=%(reversed_move_id)s>%(reversed_move)s</a> because "
                    "the option <strong>Auto Reverse Invoice if "
                    "Refused/Rejected</strong> is enabled and event "
                    "<a href=# data-oe-model=fr.einvoicing.event "
                    "data-oe-id=%(event_id)s>%(event)s</a> has been received "
                    "on this invoice.",
                    event_id=event.id,
                    event=event.display_name,
                    reversed_move_id=reversed_move.id,
                    reversed_move=reversed_move.display_name,
                )
            )
        )
        msg = self.env._(
            "Invoice %(invoice)s ID %(invoice_id)s has been auto-reversed: "
            "%(reversed_invoice)s ID %(reversed_invoice_id)s",
            invoice=move.display_name,
            invoice_id=move.id,
            reversed_invoice=reversed_move.display_name,
            reversed_invoice_id=reversed_move.id,
        )
        log_obj._info_log(result, msg)
        return reversed_move.id

    def _prepare_event(self, event_dict, move):
        event_obj = self.env["fr.einvoicing.event"]
        currency_name2id = {
            x["name"]: x["id"]
            for x in self.env["res.currency"]
            .with_context(active_test=False)
            .search_read([], ["name"])
        }
        event_vals = {
            "move_id": move.id,
            "flow_id": self.id,
            "company_id": self.company_id.id,
            "direction": "in",
            "datetime": event_dict["lc_datetime"],
            "date": event_dict["lc_datetime"].date(),
            "status": event_obj._get_status_key(event_dict["status_code"]),
            "detail_ids": [],
            "payment_ids": [],
            "attachment_ids": [],
        }
        for doc_status in event_dict.get("doc_status", []):
            if (
                doc_status.get("reason_code")
                or doc_status.get("comment")
                or doc_status.get("action_code")
            ):
                detail_dict = {
                    "reason": doc_status.get("reason_code"),
                    "comment": doc_status.get("comment"),
                    "action": doc_status.get("action_code"),
                }
                event_vals["detail_ids"].append(Command.create(detail_dict))
            for doc_characteristic in doc_status.get("doc_characteristics", []):
                if (
                    doc_characteristic.get("amount")
                    and isinstance(doc_characteristic["amount"], dict)
                    and doc_characteristic["amount"].get("currency") in currency_name2id
                    and doc_characteristic["amount"].get("float")
                ):
                    pay_dict = {
                        "date": doc_characteristic.get("date"),
                        "currency_id": currency_name2id[
                            doc_characteristic["amount"]["currency"]
                        ],
                        "amount": doc_characteristic["amount"]["float"],
                    }
                    event_vals["payment_ids"].append(Command.create(pay_dict))
        for attach in event_dict.get("attachments", []):
            event_vals["attachment_ids"].append(
                Command.create({"name": attach["filename"], "raw": attach["bin"]})
            )
        return event_vals

    def update_status_button(self):
        log_obj = self.env["fr.einvoicing.log"]
        company = self[0].company_id
        session = company._fr_ctc_get_session()
        result = {
            "log_type": "flow_update_status",
            "log_origin": "Update Status button",
            "company_id": company.id,
            "logs": [],
            "updated_count": 0,
        }
        msg = self.env._(
            "Status update requested on %(count)s flow(s) IDs %(ids)s",
            count=len(self),
            ids=self.ids,
        )
        log_obj._info_log(result, msg)
        for flow in self:
            assert flow.company_id == company
            flow._update_status(session, result)
        return self._create_log_prepare_notif_action(
            result,
            self.env._("%(count)s flow(s) status updated."),
            self.env._("No flow status updated."),
            self.env._(
                "%(count)s flow status failed to be updated: see logs for error."
            ),
        )

    def _update_status(self, session, result):
        self.ensure_one()
        log_obj = self.env["fr.einvoicing.log"]
        if self.direction != "out":
            msg = self.env._(
                "Skipping status update of flow %(flow)s ID %(flow_id)s "
                "because its direction is %(direction)s",
                flow=self.display_name,
                flow_id=self.id,
                direction=self.direction,
            )
            log_obj._info_log(result, msg)
            return
        if self.state != "sent":
            msg = self.env._(
                "Skipping status update of flow %(flow)s ID %(flow_id)s "
                "because its state is '%(state)s' and not 'sent'",
                flow=self.display_name,
                flow_id=self.id,
                state=self.state,
            )
            log_obj._info_log(result, msg)
            return
        if not self.identifier:
            msg = self.env._(
                "Skipping status update of flow %(flow)s ID %(flow_id)s "
                "because its identifier is missing",
                flow=self.display_name,
                flow_id=self.id,
            )
            log_obj._warning_log(result, msg)
            return
        try:
            res = get_flow_metadata_parsed(session, self.identifier)
        except Exception as err:
            msg = self.env._(
                "Error while updating status of flow %(flow)s ID "
                "%(flow_id)s: %(error)s",
                flow=self.display_name,
                flow_id=self.id,
                error=err,
            )
            log_obj._error_log(result, msg)
            flow_vals = {"odoo_error_details": str(err)}
            self.sudo().write(flow_vals)
            return
        # print("update_status res=")
        # pprint(res)
        vals = {}
        for key in ("state", "ap_error_details", "updated_at"):
            if res.get(key):
                vals[key] = res[key]
        if vals:
            self.sudo().write(vals)
        if vals.get("state"):
            msg = self.env._(
                "Successful status update of flow %(flow)s ID %(flow_id)s: "
                "new state is '%(new_state)s'",
                flow=self.display_name,
                flow_id=self.id,
                new_state=vals["state"],
            )
            log_obj._info_log(result, msg)
            if "updated_count" in result:
                result["updated_count"] += 1

                # Add res['acknowledgement']['details']

    #            {'acknowledgement': {'status': 'Ok'},
    # 'flowDirection': 'Out',
    # 'flowId': 'i_45455',
    # 'flowSyntax': 'Factur-X',
    # 'flowType': 'CustomerInvoice',
    # 'processingRule': 'B2B',
    # 'processingRuleSource': 'Computed',
    # 'submittedAt': '2026-04-30T13:37:56.572719Z',
    # 'updatedAt': '2026-04-30T13:37:57.100431Z'}

    def unlink(self):
        for flow in self:
            if flow.identifier:
                raise UserError(
                    self.env._(
                        "Cannot delete flow %s because it has an identifier.",
                        flow.display_name,
                    )
                )
        return super().unlink()

    def show_invoices_button(self):
        self.ensure_one()
        action = {}
        if self.move_ids and len(self.move_ids) == 1:
            move = self.move_ids
            if move.is_purchase_document():
                xmlid = "account.action_move_in_invoice_type"
            else:
                xmlid = "account.action_move_out_invoice_type"
            action = self.env["ir.actions.actions"]._for_xml_id(xmlid)
            action.update(
                {
                    "views": False,
                    "view_id": False,
                    "res_id": move.id,
                    "view_mode": "form",
                }
            )
        else:
            raise UserError(
                self.env._("Flow %s is not linked to an invoice.", self.display_name)
            )
        return action

    @api.model
    def _cron_companies(self):
        companies = (
            self.env["res.company"]
            .sudo()
            .search(
                [
                    ("fr_ctc_accredited_platform", "!=", False),
                    ("fr_ctc_auth_method", "!=", False),
                    # line below will probably be removed one day, if we see that
                    # companies also send to non-assujetis entities using the
                    # PEPPOL directory (instead of the PPF directory)
                    ("partner_id.fr_directory_entity_type", "=", "private"),
                ]
            )
        )
        return companies

    @api.model
    def _in_cron(self):
        log_obj = self.env["fr.einvoicing.log"]
        result = {
            "log_type": "flow_import_all",
            "log_origin": "Cron",
            "company_id": False,
            "logs": [],
            "new_count": 0,
        }
        log_obj._info_log(result, self.env._("Start FR einvoicing flow import cron"))
        for company in self._cron_companies():
            log_obj._info_log(
                result,
                self.env._(
                    "Start to import in company %(company)s",
                    company=company.display_name,
                ),
            )
            try:
                session = company._fr_ctc_get_session()
            except Exception as err:
                msg = self.env._(
                    "Failed to get a session in company %(company)s. Error: %(error)s",
                    company=company.display_name,
                    error=err,
                )
                log_obj._error_log(result, msg)
                continue
            company._fr_ctc_run_import(session, result)
            base_domain = [("direction", "=", "in"), ("company_id", "=", company.id)]
            flows_left_to_download = self.sudo().search(
                base_domain + [("state", "=", "created")]
            )
            if flows_left_to_download:
                msg = self.env._(
                    "Found %(count)s incoming flows that are still waiting "
                    "to be downloaded",
                    count=len(flows_left_to_download),
                )
                log_obj._info_log(result, msg)
                for flow in flows_left_to_download:
                    flow._download(session, result)
            flows_left_to_process = self.sudo().search(
                base_domain + [("state", "=", "downloaded")]
            )
            if flows_left_to_process:
                msg = self.env._(
                    "Found %(count)s incoming flows that are still waiting "
                    "to be processed",
                    count=len(flows_left_to_process),
                )
                log_obj._info_log(result, msg)
                for flow in flows_left_to_process:
                    flow._process(result)
        log_obj._info_log(result, self.env._("End of FR einvoicing flow import cron"))
        log_obj._create_log(result)

    @api.model
    def _out_cron(self):
        log_obj = self.env["fr.einvoicing.log"]
        result = {
            "log_type": "flow_send_all",
            "log_origin": "Cron",
            "company_id": False,
            "logs": [],
            "new_count": 0,
            "updated_count": 0,
        }
        log_obj._info_log(result, self.env._("Start FR einvoicing outgoing flow cron"))
        for company in self._cron_companies():
            log_obj._info_log(
                result,
                self.env._(
                    "Start to process outgoing flows in company %(company)s",
                    company=company.display_name,
                ),
            )
            try:
                session = company._fr_ctc_get_session()
            except Exception as err:
                msg = self.env._(
                    "Failed to get a session in company %(company)s. Error: %(error)s",
                    company=company.display_name,
                    error=err,
                )
                log_obj._error_log(result, msg)
                continue
            base_domain = [("direction", "=", "out"), ("company_id", "=", company.id)]
            flows_to_generate = self.sudo().search(
                base_domain + [("state", "=", "created")]
            )
            if flows_to_generate:
                msg = self.env._(
                    "Found %(count)s outgoing flows that are waiting to be generated",
                    count=len(flows_to_generate),
                )
                log_obj._info_log(result, msg)
                for flow in flows_to_generate:
                    flow._generate(result)
            flows_to_send = self.sudo().search(
                base_domain + [("state", "=", "generated")]
            )
            if flows_to_send:
                msg = self.env._(
                    "Found %(count)s outgoing flows that are waiting to be sent",
                    count=len(flows_to_send),
                )
                log_obj._info_log(result, msg)
                for flow in flows_to_send:
                    flow._send(session, result)
            logger.debug("sleep a few seconds before updating status")
            time.sleep(3)
            update_status_flows = self.sudo().search(
                base_domain + [("state", "=", "sent")], order="id"
            )
            if update_status_flows:
                msg = self.env._(
                    "Found %(count)s sent flows waiting for a status update",
                    count=len(update_status_flows),
                )
                log_obj._info_log(result, msg)
                for flow in update_status_flows:
                    flow._update_status(session, result)
        log_obj._info_log(result, self.env._("End of FR einvoicing outgoing flow cron"))
        log_obj._create_log(result)

    def back2created_button(self):
        for flow in self:
            if flow.state not in ("error", "cancel", "generated", "downloaded"):
                raise UserError(
                    self.env._(
                        "You cannot set back to created flow '%(flow)s' because "
                        "it is in state '%(flow_state)s'. It is only possible "
                        "on flows in state 'Error', 'Cancelled', 'Generated' "
                        "or 'Downloaded'.",
                        flow=flow.display_name,
                        flow_state=dict(
                            flow._fields["state"]._description_selection(self.env)
                        ).get(flow.state),
                    )
                )
        self.sudo().write(
            {
                "state": "created",
                "file_bin": False,
                "filename": False,
                "ap_error_details": False,
                "odoo_error_details": False,
                "data_dict_txt": False,
                "cancel_comment": False,
            }
        )

    def delete_draft_invoice(self):
        self.ensure_one()
        assert self.move_id
        assert self.move_id.state == "draft"
        self.sudo().message_post(
            body=Markup(
                self.env._(
                    "Deleting the draft Vendor Bill <strong>%s</strong>.",
                    self.move_id.display_name,
                )
            )
        )
        self.move_id.with_context(fr_einvoicing_force_unlink=True).unlink()
        self.sudo().write(
            {
                "ap_error_details": False,
                "odoo_error_details": False,
                "state": "downloaded",
                "data_dict_txt": False,
            }
        )
