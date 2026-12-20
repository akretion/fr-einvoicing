# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging
from datetime import timedelta

from markupsafe import Markup
from stdnum import vatin
from stdnum.exceptions import InvalidComponent
from stdnum.exceptions import ValidationError as NumberError
from stdnum.fr.siren import is_valid as siren_is_valid
from stdnum.fr.siret import is_valid as siret_is_valid

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import html2plaintext

logger = logging.getLogger(__name__)

DEFAULT_UPDATE_PARTNER_IF_OLDER_THAN_DAYS = 30
DEFAULT_UPDATE_PRIVATE_INACTIVE_PARTNER_IF_OLDER_THAN_DAYS = 5
SUPERPDP_SANDBOX_SIREN = ("000000001", "000000002")
# SIREN of the French State (« État ») used to invoice the State services through
# Chorus Pro: the VAT number of each ministry or agency is another one
STATE_SIREN = "110002011"
# SIRET of a partner with a SIREN and no NIC (l10n_fr_siret, and the Odoo 14 data)
MASKED_NIC = "*****"


def _no_spaces(value):
    return value and "".join(x for x in value if not x.isspace()) or False


def _vat_status(vat):
    """« valid », « invalid » (python-stdnum checks the number of this country and
    it is wrong) or « unknown » (no country code, or a country python-stdnum cannot
    check: the number is not proved wrong)"""
    if not vat[:2].isalpha():
        return "unknown"
    try:
        # Validator of the country (same lookup as vatin.validate)
        vatin._get_cc_module(vat[:2])
    except InvalidComponent:
        return "unknown"
    try:
        vatin.validate(vat)
    except NumberError:
        return "invalid"
    return "valid"


try:
    from pyfrctc import (
        get_directory_lines_parsed,
        get_directory_siren_parsed,
        get_directory_siret_parsed,
    )
except (OSError, ImportError) as err:
    logger.debug("Cannot import pyfrctc. Error details below.")
    logger.debug(err)


class ResPartner(models.Model):
    _inherit = "res.partner"

    fr_directory_line_ids = fields.One2many(
        "fr.directory.line",
        "partner_id",
        string="Directory Lines",
        readonly=True,
        help="E-invoicing Directory Lines for France",
    )
    fr_directory_line_active_count = fields.Integer(
        compute="_compute_fr_directory_line_active_count",
        string="# of Active Directory Lines",
    )
    fr_directory_name = fields.Char(
        string="Entity Name in Directory",
        help="Name of the legal entity in the eInvoicing directory for France",
        compute="_compute_fr_directory_reset_parent",
        store=True,
        copy=False,
    )
    fr_directory_entity_type = fields.Selection(
        [  # entityType
            ("private_inactive", "Inactive Private VAT Registered"),
            ("private", "Private VAT Registered"),  # PrivateVatRegistered
            ("public", "Public Sector"),  # Public
            ("no", "Not Present"),
        ],
        string="Directory Status",
        compute="_compute_fr_directory_reset_parent",
        store=True,
        copy=False,
        tracking=150,
    )
    fr_directory_closed = fields.Boolean(
        compute="_compute_fr_directory_reset_parent",
        store=True,
        tracking=200,
        string="Entity Closed",
    )  # administrativeStatus = C
    fr_directory_siren = fields.Char(
        string="Query SIREN",
        copy=False,
        readonly=True,
        help="SIREN used to query the directory. "
        "Field used to check that the SIREN hasn't been changed on the partner.",
    )
    fr_directory_siret = fields.Char(
        string="Query SIRET",
        copy=False,
        readonly=True,
        help="SIRET used to query the directory. Field used to check that the "
        "SIRET hasn't been changed on a public sector entity.",
    )
    fr_directory_entity_changed_warning = fields.Html(
        compute="_compute_fr_directory_entity_changed_warning"
    )
    fr_directory_last_sync_date = fields.Date(  # no need for datetime, date is enough.
        string="Directory Last Sync",
        compute="_compute_fr_directory_reset_parent",
        store=True,
        copy=False,
    )
    default_fr_directory_line_id = fields.Many2one(
        "fr.directory.line",
        string="Default Directory Line",
        copy=False,
        domain="[('partner_id', '=', commercial_partner_id), ('state', '=', 'active')]",
    )
    fr_directory_line_show = fields.Boolean(
        compute="_compute_fr_directory_line_show",
        string="Show field Default Directory Line",
    )
    fr_directory_show_warning_missing_siren = fields.Boolean(
        compute="_compute_fr_directory_show_warning_missing_siren"
    )
    fr_directory_show_warning_closed = fields.Boolean(
        related="commercial_partner_id.fr_directory_closed",
        string="Display warning for closed entity",
    )

    @api.depends("type", "parent_id", "fr_directory_entity_type", "fr_directory_closed")
    def _compute_fr_directory_line_show(self):
        for partner in self:
            show = False
            cpartner = partner.commercial_partner_id
            if (
                cpartner.fr_directory_entity_type in ("private", "public")
                and not cpartner.fr_directory_closed
                and (not partner.parent_id or partner.type == "invoice")
            ):
                show = True
            partner.fr_directory_line_show = show

    @api.depends("fr_directory_line_ids")
    def _compute_fr_directory_line_active_count(self):
        rg_res = self.env["fr.directory.line"]._read_group(
            [("partner_id", "in", self.ids), ("state", "=", "active")],
            groupby=["partner_id"],
            aggregates=["__count"],
        )
        mapped_data = {partner.id: line_count for (partner, line_count) in rg_res}
        for partner in self:
            partner.fr_directory_line_active_count = mapped_data.get(partner.id, 0)

    @api.depends(
        "fr_directory_siren",
        "siren",
        "fr_directory_siret",
        "fr_directory_entity_type",
        "siret",
    )
    def _compute_fr_directory_entity_changed_warning(self):
        for partner in self:
            warn_msg = None
            if (
                partner.fr_directory_entity_type == "public"
                and partner.fr_directory_siret
                and partner.fr_directory_siret != partner._get_siret()
            ):
                warn_msg = Markup(
                    self.env._(
                        "<strong>SIRET has been changed</strong> on this public-sector "
                        "partner. SIRET should never be changed on public sector "
                        "partners: create a new partner instead."
                    )
                )
            elif (
                partner.fr_directory_siren
                and partner.fr_directory_siren != partner._get_siren()
            ):
                warn_msg = Markup(
                    self.env._(
                        "<strong>SIREN has been changed</strong> on this partner ! "
                        "You should create a new partner instead."
                    )
                )
            partner.fr_directory_entity_changed_warning = warn_msg

    @api.depends("vat", "siren", "is_company", "parent_id", "is_france_country")
    def _compute_fr_directory_show_warning_missing_siren(self):
        for partner in self:
            show_warning = False
            if (
                partner.is_company
                and not partner.parent_id
                and (not partner.vat or partner.vat == "/")
                and not partner.siren
                and partner.is_france_country
            ):
                show_warning = True
            partner.fr_directory_show_warning_missing_siren = show_warning

    @api.depends("parent_id")
    def _compute_fr_directory_reset_parent(self):
        for partner in self:
            if partner.parent_id:
                partner.fr_directory_entity_type = False
                partner.fr_directory_closed = False
                partner.fr_directory_name = False
                partner.fr_directory_last_sync_date = False

    @api.constrains("fr_directory_entity_type", "fr_directory_last_sync_date")
    def _fr_directory_check(self):
        for partner in self:
            if (
                partner.fr_directory_entity_type
                and not partner.fr_directory_last_sync_date
            ):
                raise ValidationError(
                    self.env._(
                        "Partner '%s' has a Directory Status but no "
                        "Directory Last Sync Date.",
                        partner.display_name,
                    )
                )

    def fr_directory_sync_button(self):
        self.ensure_one()
        assert not self.parent_id
        company = self.company_id or self.env.company
        origin = self.env._("Partner Button")
        action = self._fr_directory_sync_logs(company, origin)
        return action

    def _fr_directory_sync_logs(self, company, origin):
        self.ensure_one()
        assert not self.parent_id
        assert company
        assert origin
        log_obj = self.env["fr.einvoicing.log"]
        result = {
            "log_type": "directory_single",
            "log_origin": origin,
            "company_id": False,
            "logs": [],
            "new_count": 0,
            "updated_count": 0,
        }
        session = company._fr_ctc_get_session()
        action = self._fr_directory_sync(session, result)
        self._fr_directory_chatter_log(origin, result)
        log_obj._create_log(result)
        return action

    def _fr_directory_chatter_log(self, origin, result):
        self.ensure_one()
        msg_list = [self.env._("Directory sync. Origin: %s.", origin)]
        if result["new_count"]:
            msg_list.append(
                self.env._("%s directory lines created.", result["new_count"])
            )
        if result["updated_count"]:
            msg_list.append(
                self.env._("%s directory lines updated.", result["updated_count"])
            )
        if not result["new_count"] and not result["updated_count"]:
            msg_list.append(self.env._("No changes."))
        self.message_post(body=" ".join(msg_list))

    @api.model
    def _fr_directory_sync_cron(self):
        logger.info("Start FR eInvoicing directory sync cron")
        log_obj = self.env["fr.einvoicing.log"]
        result = {
            "log_type": "directory_all",
            "log_origin": "Cron",
            "company_id": False,
            "logs": [],
            "new_count": 0,
            "updated_count": 0,
        }
        today = fields.Date.context_today(self)
        company = self.company_id or self.env.company
        try:
            session = company._fr_ctc_get_session()
        except Exception as e:
            log_obj._error_log(result, str(e))
            log_obj._create_log(result)
            return
        days_active, days_inactive = self._fr_directory_sync_if_old_get_days(result)
        log_obj._info_log(result, "Start of the directory sync cron.")
        log_obj._info_log(
            result,
            f"Partners with active directory lines with last update date older "
            f"than {days_active} days will be updated.",
        )
        log_obj._info_log(
            result,
            f"Partners without active directory lines with last update date older "
            f"than {days_inactive} days will be updated.",
        )
        active_domain = [
            ("parent_id", "=", False),
            ("fr_directory_entity_type", "in", ("public", "private")),
            ("fr_directory_closed", "=", False),
            "|",
            ("fr_directory_last_sync_date", "<", today - timedelta(days_active)),
            ("fr_directory_last_sync_date", "=", False),
        ]
        self._fr_directory_cron_sync_partners(
            active_domain, "with active directory lines", session, result
        )
        inactive_domain = [
            ("parent_id", "=", False),
            ("fr_directory_entity_type", "=", "private_inactive"),
            ("fr_directory_closed", "=", False),
            "|",
            ("fr_directory_last_sync_date", "<", today - timedelta(days_inactive)),
            ("fr_directory_last_sync_date", "=", False),
        ]

        self._fr_directory_cron_sync_partners(
            inactive_domain, "without active directory lines", session, result
        )
        fr_country_codes = self.env["res.company"]._get_france_country_codes()
        fr_domain = [
            ("parent_id", "=", False),
            ("fr_directory_entity_type", "=", False),
            ("country_id.code", "in", fr_country_codes),
            "|",
            ("vat", "not in", ("/", False)),
            ("siren", "!=", False),
        ]
        self._fr_directory_cron_sync_partners(
            fr_domain, "from France with SIREN or VAT number", session, result
        )
        logger.info("Start update of PEPPOL status")
        dir_lines_to_update = (
            self.env["fr.directory.line"]
            .sudo()
            .search(
                [
                    ("state", "=", "active"),
                    ("partner_entity_type", "=", "private"),
                    "|",
                    "|",
                    ("peppol_status_date", "=", False),
                    ("peppol_status_date", "<", today - timedelta(days_active)),
                    ("peppol_status", "in", ("query_failed", "not_present")),
                ]
            )
        )
        dir_lines_to_update.peppol_status_update()
        logger.info("End of PEPPOL status update")
        log_obj._info_log(result, "End of the directory sync cron.")
        log_obj._create_log(result)
        logger.info("End of FR eInvoicing directory sync cron")

    @api.model
    def _fr_directory_cron_sync_partners(self, domain, partner_type, session, result):
        log_obj = self.env["fr.einvoicing.log"]
        partners = self.search(domain)
        log_obj._info_log(
            result, f"Start to update {len(partners)} partners {partner_type}"
        )
        for partner in partners:
            try:
                partner._fr_directory_sync(session, result)
            except Exception as e:
                msg = (
                    f"Directory sync for partner {partner.display_name} "
                    f"ID {partner.id} failed. Error: {str(e)}"
                )
                log_obj._warning_log(result, msg)

    @api.model
    def _fr_directory_sync_if_old_get_days(self, result):
        log_obj = self.env["fr.einvoicing.log"]
        prefix = "fr_directory"
        days_config = [
            {
                "key": f"{prefix}.update_partner_if_older_than_days",
                "default": DEFAULT_UPDATE_PARTNER_IF_OLDER_THAN_DAYS,
            },
            {
                "key": f"{prefix}.update_private_inactive_partner_if_older_than_days",
                "default": DEFAULT_UPDATE_PRIVATE_INACTIVE_PARTNER_IF_OLDER_THAN_DAYS,
            },
        ]
        res = []
        for day_config in days_config:
            key = day_config["key"]
            days_str = (
                self.env["ir.config_parameter"]
                .sudo()
                .get_param(key, default=str(day_config["default"]))
            )
            try:
                days = int(days_str)
                msg = f"{key} = {days} days"
            except Exception:
                days = day_config["default"]
                msg = (
                    f"Failed to convert ir.config_parameter {key} ({days_str}) "
                    f"to integer. Using default value {days} days"
                )
                log_obj._warning_log(result, msg)
            if days < 0:
                days = day_config["default"]
                msg = (
                    f"ir.config_parameter {key} ({days}) is negative. "
                    f"Using default value: {days} days"
                )
                log_obj._warning_log(result, msg)
            res.append(days)
        return res

    def _fr_directory_sync(self, session, result, peppol_status_update=True):  # noqa: C901
        self.ensure_one()
        assert not self.parent_id
        log_obj = self.env["fr.einvoicing.log"]
        dline_obj = self.env["fr.directory.line"]
        action = {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",  # changed to warning/danger below if needed
                "title": self.env._("Directory Synced"),
                "next": {
                    "type": "ir.actions.client",
                    "tag": "soft_reload",
                },
            },
        }
        siren = self._get_siren(raise_if_none=True)
        err_msg = self._fr_directory_siren_change_error(siren=siren)
        if err_msg:
            raise UserError(err_msg)
        if siren in SUPERPDP_SANDBOX_SIREN:
            msg = (
                f"SUPER PDP demo partner {self.display_name} SIREN {siren} "
                "is not in the directory"
            )
            log_obj._info_log(result, msg)
            return
        try:
            siren_parsed = get_directory_siren_parsed(session, siren)
        except Exception as err:
            raise UserError(
                self.env._(
                    "Failed to query directory with SIREN '%(siren)s'. Error: %(err)s",
                    siren=siren,
                    err=err,
                )
            ) from err
        logger.debug(f"Result of get_directory_siren_parsed: {siren_parsed}")
        vals = {}
        for key, value in siren_parsed.items():
            vals[f"fr_directory_{key}"] = value
        vals["fr_directory_last_sync_date"] = fields.Date.context_today(self)
        siret_parsed = {}
        if not vals.get("fr_directory_closed"):
            if vals["fr_directory_entity_type"] == "private":
                siren_or_siret = siren
            elif vals["fr_directory_entity_type"] == "public":
                siret = self._get_siret(raise_if_none=False)
                if not siret:
                    raise UserError(
                        self.env._(
                            "SIRET is not set on partner '%(partner)s', "
                            "which is a public entity. Public entites are "
                            "identified by SIRET (SIREN is not enough for "
                            "a public entity).",
                            partner=self.display_name,
                        )
                    )
                err_msg = self._fr_directory_siret_change_error(siret=siret)
                if err_msg:
                    raise UserError(err_msg)
                siren_or_siret = siret
                try:
                    siret_parsed = get_directory_siret_parsed(session, siret)
                except Exception as err:
                    raise UserError(
                        self.env._(
                            "Failed to query directory with SIRET '%(siret)s'. "
                            "Error: %(err)s",
                            siret=siret,
                            err=err,
                        )
                    ) from err
                vals["fr_directory_siret"] = siret
                logger.debug(f"Result of get_directory_siret_parsed: {siret_parsed}")
                if siret_parsed.get("name"):
                    vals["fr_directory_name"] = siret_parsed["name"]
                if siret_parsed.get("closed"):
                    vals["fr_directory_closed"] = True
                if siret_parsed.get("entity_type") == "no":
                    vals["fr_directory_entity_type"] = "no"
        self.write(vals)
        if vals.get("fr_directory_closed"):
            msg = (
                f"Partner {self.display_name} ID {self.id} is marked as closed "
                "in FR directory. Disabling all its directory lines."
            )
            log_obj._warning_log(result, msg)
            self.fr_directory_line_ids.filtered(lambda x: x.state != "disabled").write(
                {"state": "disabled"}
            )
            action["params"].update(
                {
                    "type": "danger",
                    "sticky": True,
                    "message": self.env._(
                        "Partner '%(partner)s' SIREN %(siren)s is marked as closed "
                        "in the directory.",
                        partner=self.display_name,
                        siren=siren,
                    ),
                }
            )
            return action
        if vals["fr_directory_entity_type"] == "no":
            msg = f"Partner {self.display_name} SIREN {siren} is not in the directory."
            log_obj._info_log(result, msg)
            self.fr_directory_line_ids.filtered(lambda x: x.state != "disabled").write(
                {"state": "disabled"}
            )
            action["params"].update(
                {
                    "type": "warning",
                    "message": self.env._(
                        "Partner '%(partner)s' SIREN %(siren)s is not in "
                        "the directory.",
                        partner=self.display_name,
                        siren=siren,
                    ),
                }
            )
            return action
        assert siren_or_siret
        try:
            api_dir_lines_dict = get_directory_lines_parsed(
                session, siren_or_siret, siret_parsed=siret_parsed
            )
        except Exception as err:
            raise UserError(
                self.env._(
                    "Failed to query directory with SIREN or SIRET "
                    "'%(siren_or_siret)s'. Error: %(err)s",
                    siren_or_siret=siren_or_siret,
                    err=err,
                )
            ) from err
        msg = (
            f"{len(api_dir_lines_dict)} directory lines retreived by API for "
            f"partner {self.display_name} ID {self.id}"
        )
        log_obj._info_log(result, msg)
        # Compare with existing lines: create/update/archive
        existing_dir_lines_sr = dline_obj.with_context(active_test=False).search_read(
            [("partner_id", "=", self.id)],
            ["identifier", "state", "type", "routing_code_name", "commitment_required"],
        )
        existing_identifier2vals = {
            line["identifier"]: line for line in existing_dir_lines_sr
        }
        to_archive_line_ids = {line["id"] for line in existing_dir_lines_sr}
        to_create_vals_list = []
        diff_fields = ["state", "routing_code_name", "commitment_required"]
        msgs = []
        updated_line_count = 0
        for identifier, dir_line_vals in api_dir_lines_dict.items():
            if identifier in existing_identifier2vals:
                dline_id = existing_identifier2vals[identifier]["id"]
                to_archive_line_ids.remove(dline_id)
                # fields_to_check
                wvals = {}
                for dfield in diff_fields:
                    if (
                        dir_line_vals[dfield]
                        != existing_identifier2vals[identifier][dfield]
                    ):
                        wvals[dfield] = dir_line_vals[dfield]
                if wvals:
                    dir_line = dline_obj.browse(dline_id)
                    logger.debug(
                        f"Updating directory line {identifier} ID {dline_id} "
                        f"with vals={wvals}"
                    )
                    dir_line.sudo().write(wvals)
                    updated_line_count += 1
            else:
                cvals = dict(dir_line_vals, partner_id=self.id, identifier=identifier)
                to_create_vals_list.append(cvals)

        if to_create_vals_list:
            dline_obj.sudo().create(to_create_vals_list)
            msgs.append(
                self.env._("%d directory lines created.", len(to_create_vals_list))
            )
            result["new_count"] += len(to_create_vals_list)
        if updated_line_count:
            msgs.append(self.env._("%d directory lines updated.", updated_line_count))
            result["updated_count"] += updated_line_count
        if to_archive_line_ids:
            to_archive_lines = dline_obj.browse(list(to_archive_line_ids))
            to_archive_lines.sudo().write({"state": "disabled"})
            msgs.append(
                self.env._("%d directory lines archived.", len(to_archive_line_ids))
            )
            result["updated_count"] += len(to_archive_line_ids)
        if not self.fr_directory_line_ids.filtered(lambda x: x.state == "active"):
            if self.fr_directory_entity_type == "private":
                self.write({"fr_directory_entity_type": "private_inactive"})
            elif self.fr_directory_entity_type == "public":
                raise UserError(
                    self.env._(
                        "Public sector partner '%s' doesn't have any active "
                        "directory line. This should never happen.",
                        self.display_name,
                    )
                )
        if peppol_status_update and self.fr_directory_entity_type == "private":
            active_dir_lines = dline_obj.search(
                [("partner_id", "=", self.id), ("state", "=", "active")]
            )
            active_dir_lines._peppol_status_update_if_ko_or_old(days=1)
        message = msgs and " ".join(msgs) or self.env._("Directory line(s) unchanged.")
        log_obj._info_log(
            result,
            f"Directory lines of partner {self.display_name} ID {self.id}: "
            f"{len(to_create_vals_list)} created, {updated_line_count} "
            f"updated and {len(to_archive_line_ids)} archived.",
        )
        action["params"]["message"] = message
        return action

    def _fr_directory_confirm_common_checks(self):
        """This methods returns an error message as string when there is a problem.
        It returns None when everything is OK.
        It is used both at sale.order confirmation and invoice confirmation
        """
        self.ensure_one()
        assert self.fr_directory_entity_type in ("public", "private")
        if self.fr_directory_closed:
            err_msg = self.env._(
                "Partner '%s' is marked as closed in the directory.", self.display_name
            )
            return err_msg
        if self.fr_directory_entity_type == "public":
            return self._fr_directory_siret_change_error()
        elif self.fr_directory_entity_type == "private":
            return self._fr_directory_siren_change_error()

    def _fr_directory_siret_change_error(self, siret=None):
        """This method is designed to avoid duplicate error messages
        between _fr_directory_common_partner_check() and _fr_directory_sync()"""
        self.ensure_one()
        if siret is None:
            siret = self._get_siret(raise_if_none=False)
        if self.fr_directory_siret and siret != self.fr_directory_siret:
            err_msg = self.env._(
                "SIRET currently configured on the public sector partner "
                "'%(partner)s' is %(siret)s, which is different from "
                "SIRET previously used to query the directory "
                "(%(fr_directory_siret)s). SIRET should not be changed "
                "on public-sector partners.",
                partner=self.display_name,
                siret=siret or self.env._("empty"),
                fr_directory_siret=self.fr_directory_siret,
            )
            return err_msg
        return None

    def _fr_directory_siren_change_error(self, siren=None):
        """This method is designed to avoid duplicate error messages
        between _fr_directory_common_partner_check() and _fr_directory_sync()"""
        self.ensure_one()
        if siren is None:
            siren = self._get_siren(raise_if_none=True)
        if self.fr_directory_siren and siren != self.fr_directory_siren:
            err_msg = self.env._(
                "SIREN currently configured on partner '%(partner)s' "
                "is %(siren)s, which is different from the SIREN previously "
                "used to query the directory (%(fr_directory_siren)s). "
                "It means that a user changed the SIREN on this partner. "
                "SIREN should never be changed on "
                "partners: a new partner should be created instead.",
                partner=self.display_name,
                siren=siren or self.env._("empty"),
                fr_directory_siren=self.fr_directory_siren,
            )
            return err_msg
        return None

    def _fr_directory_check_siren_siret_vat(self):  # noqa: C901
        """Called by method of res.config.settings
        Returns True if something was emptied, rewritten, filled or is to be
        checked (the partner is listed).

        A value proved wrong is emptied; before each emptying, the old values and
        the reason are posted in the chatter of the partner, to restore them if
        needed. Not emptied:
        - a foreign VAT next to a French SIREN (establishment in France of a foreign
          company);
        - the State SIREN 110002011 (Chorus Pro) with the VAT of a ministry;
        - a SIREN without NIC (SIRET « 123456789***** »);
        - a SIREN because of the SIRET: the SIRET is computed from the SIREN and the
          NIC (l10n_fr_siret), an out of date SIRET is computed again, its old value
          posted; it only fills an empty SIREN or NIC.
        A VAT in small letters or with spaces is normalised. The write never makes
        the button fail (l10n_fr_siret refuses a French VAT that does not end with
        the SIREN).
        """
        self.ensure_one()
        ini_siren, ini_nic, ini_siret, ini_vat = (
            self.siren,
            self.nic,
            self.siret,
            self.vat,
        )
        if ini_siren in SUPERPDP_SANDBOX_SIREN or ini_vat in (
            "FR42000000001",
            "FR43000000002",
        ):
            logger.info(
                f"Partner {self.display_name} is a SUPERPDP demo partner. No change."
            )
            return False
        _ = self.env._
        siren = _no_spaces(ini_siren)
        nic = _no_spaces(ini_nic)
        siret = _no_spaces(ini_siret)
        vals = {}
        # (action, [(field, old value)]): posted before the write
        traces = []
        # Posted once, nothing written
        reports = []
        siret_traced = False
        nic_emptied = False

        def olds(*names):
            values = {"SIREN": ini_siren, "NIC": ini_nic, "SIRET": ini_siret}
            return [(name, values[name]) for name in names if values[name]]

        # VAT
        vat = False
        vat_valid = False
        if ini_vat:
            vat = (_no_spaces(ini_vat) or "").upper() or False
            if not vat:
                # Spaces only
                vals["vat"] = False
            elif vat == "/":
                if vat != ini_vat:
                    vals["vat"] = vat
            else:
                status = _vat_status(vat)
                if status == "invalid":
                    vals["vat"] = False
                    if vat.startswith("FR") and not siren and siren_is_valid(vat[4:]):
                        siren = vals["siren"] = vat[4:]
                        action = (
                            Markup(
                                _(
                                    "VAT number emptied: it is not valid, but the "
                                    "SIREN it contains, %s, is valid and has been "
                                    "set."
                                )
                            )
                            % siren
                        )
                    else:
                        action = Markup(
                            _(
                                "VAT number emptied: it is not valid (wrong check "
                                "digits or format)."
                            )
                        )
                    traces.append((action, [(_("VAT"), ini_vat)]))
                    vat = False
                elif status == "valid":
                    vat_valid = True
                    if vat != ini_vat:
                        vals["vat"] = vat
                else:
                    vals["vat"] = False
                    traces.append(
                        (
                            Markup(
                                _(
                                    "VAT number emptied: python-stdnum cannot check "
                                    "it (no country code, or a country it does not "
                                    "know)."
                                )
                            ),
                            [(_("VAT"), ini_vat)],
                        )
                    )
                    vat = False

        def vat_mismatch(a_siren):
            return (
                vat_valid
                and vat.startswith("FR")
                and not vat.endswith(a_siren)
                and a_siren != STATE_SIREN
            )

        # SIREN
        siren_emptied = False
        if siren and "siren" not in vals:
            action = False
            if not siren_is_valid(siren):
                action = Markup(
                    _(
                        "SIREN and NIC emptied: the SIREN is not valid (wrong check "
                        "digit)."
                    )
                )
            elif vat_mismatch(siren):
                action = (
                    Markup(
                        _(
                            "SIREN and NIC emptied: the SIREN does not match the "
                            "French VAT number %s, which is kept."
                        )
                    )
                    % vat
                )
            if action:
                traces.append((action, olds("SIREN", "NIC", "SIRET")))
                siret_traced = True
                vals.update({"siren": False, "nic": False})
                siren = nic = False
                siren_emptied = True
            elif siren != ini_siren:
                vals["siren"] = siren
        elif ini_siren and not siren:
            # Spaces only
            vals["siren"] = False

        # NIC
        if nic and siren:
            if not siret_is_valid(siren + nic):
                traces.append(
                    (
                        Markup(
                            _(
                                "NIC emptied: it does not form a valid SIRET with "
                                "the SIREN."
                            )
                        ),
                        olds("NIC", "SIRET"),
                    )
                )
                siret_traced = True
                vals["nic"] = False
                nic = False
                nic_emptied = True
            elif nic != ini_nic:
                vals["nic"] = nic
        elif ini_nic and not nic:
            # Spaces only
            vals["nic"] = False

        # SIRET: computed from the SIREN and the NIC (l10n_fr_siret), it never
        # empties the SIREN; it fills an empty SIREN or NIC, and an out of date SIRET
        # is computed again, its old value posted
        infos = []
        rebuilt = Markup(
            _("SIRET computed again from the SIREN and the NIC: it did not match them.")
        )
        if ini_siret and not siren_emptied:
            masked = bool(siret) and siret.endswith(MASKED_NIC)
            head = (siret or "")[:9]
            full_valid = bool(siret) and not masked and siret_is_valid(siret)
            if not siren:
                if not siret:
                    # Spaces only
                    vals["siren"] = False
                elif not siren_is_valid(head):
                    traces.append(
                        (
                            Markup(
                                _(
                                    "SIRET emptied: it is not valid and no SIREN "
                                    "allows to compute it again."
                                )
                            ),
                            olds("SIRET"),
                        )
                    )
                    vals["siren"] = False
                elif vat_mismatch(head):
                    reports.append(
                        Markup(
                            _(
                                "The SIRET %(siret)s and the French VAT number "
                                "%(vat)s do not match: the SIREN has not been "
                                "filled. Nothing has been changed."
                            )
                        )
                        % {"siret": siret, "vat": vat}
                    )
                else:
                    siren = vals["siren"] = head
                    if nic and not siret_is_valid(siren + nic):
                        # The NIC is checked with the SIREN taken from the SIRET
                        traces.append(
                            (
                                Markup(
                                    _(
                                        "NIC emptied: it does not form a valid SIRET "
                                        "with the SIREN."
                                    )
                                ),
                                olds("NIC", "SIRET"),
                            )
                        )
                        vals["nic"] = nic = False
                        nic_emptied = True
                    if full_valid and not nic and not nic_emptied:
                        nic = vals["nic"] = siret[9:]
                        infos.append(
                            Markup(
                                _(
                                    "SIREN %(siren)s and NIC %(nic)s set from the "
                                    "SIRET %(siret)s."
                                )
                            )
                            % {"siren": siren, "nic": nic, "siret": siret}
                        )
                    else:
                        infos.append(
                            Markup(_("SIREN %(siren)s set from the SIRET %(siret)s."))
                            % {"siren": siren, "siret": siret}
                        )
                        # The NIC part of the SIRET is lost when it is computed again
                        if siren + (nic or MASKED_NIC) != siret and not any(
                            old == ("SIRET", ini_siret)
                            for _a, olds_ in traces
                            for old in olds_
                        ):
                            traces.append((rebuilt, olds("SIRET")))
            elif full_valid and head == siren and not nic and not nic_emptied:
                nic = vals["nic"] = siret[9:]
                infos.append(
                    Markup(_("NIC %(nic)s set from the SIRET %(siret)s."))
                    % {"nic": nic, "siret": siret}
                )
            elif siret != siren + (nic or MASKED_NIC):
                # Out of date SIRET: computed again from the SIREN and the NIC
                vals.setdefault("siren", siren)
                if nic:
                    vals.setdefault("nic", nic)
                if not siret:
                    # Spaces only: nothing to restore
                    infos.append(rebuilt)
                # A SIRET « SIREN***** » of the same SIREN holds nothing more
                elif not siret_traced and not (masked and head == siren):
                    traces.append((rebuilt, olds("SIRET")))

        # l10n_fr_siret refuses to write the SIREN, the NIC or the VAT when the French
        # VAT does not end with the SIREN (State SIREN with the VAT of a ministry): a
        # correction without trace is then left out
        final_siren = vals.get("siren", ini_siren)
        final_vat = _no_spaces(vals.get("vat", ini_vat)) or ""
        if (
            not traces
            and final_siren
            and final_vat.upper().startswith("FR")
            and not final_vat.upper().endswith(final_siren)
        ):
            vals = {}
            infos = []

        if traces or vals:
            try:
                with self.env.cr.savepoint():
                    # The old values are posted before they are emptied
                    for action, old_values in traces:
                        self.message_post(
                            body=Markup(
                                _(
                                    "%(action)s Old value(s), to restore if needed: "
                                    "%(old)s."
                                )
                            )
                            % {
                                "action": action,
                                "old": Markup(", ").join(
                                    Markup("%s <strong>%s</strong>") % (name, value)
                                    for name, value in old_values
                                ),
                            }
                        )
                    for info in infos:
                        self.message_post(body=info)
                    if vals:
                        logger.info(
                            "Writing %s on partner %s ID %s",
                            vals,
                            self.display_name,
                            self.id,
                        )
                        self.write(vals)
            except ValidationError as error:
                logger.info(
                    "Check of partner %s ID %s not written: %s",
                    self.display_name,
                    self.id,
                    error,
                )
                if not traces:
                    return False
                reports.append(
                    Markup(
                        _(
                            "Correction not written, l10n_fr_siret refuses it: %s. "
                            "Nothing has been changed."
                        )
                    )
                    % str(error)
                )
                traces = infos = []
        if reports:
            self._fr_directory_check_post_once(reports)
        return bool(traces or infos or reports)

    def _fr_directory_check_post_once(self, msgs):
        """Post each message of the check once: a message already in the chatter of
        the partner is not posted again at the next run."""
        self.ensure_one()
        done = {
            html2plaintext(body or "").strip()
            for body in self.message_ids.mapped("body")
        }
        for msg in msgs:
            if html2plaintext(msg).strip() not in done:
                self.message_post(body=msg)

    def _fr_directory_should_sync_upon_confirmation(self):
        self.ensure_one()
        assert not self.parent_id
        if (
            not self.fr_directory_entity_type
            and self.is_company
            and self.is_france_country
            and self._get_siren()
        ) or self.fr_directory_entity_type == "private_inactive":
            return True
        return False

    def fr_reset_directory(self):
        self.ensure_one()
        self.fr_directory_line_ids.unlink()
        self.write(
            {
                "fr_directory_siren": False,
                "fr_directory_siret": False,
            }
        )
        self.message_post(
            body=Markup(
                self.env._(
                    "<strong>Reset of the query SIREN/SIRET</strong> "
                    "and deletion of all directory lines. "
                    "Reminder: this feature is dangerous, it should not be used to "
                    "change a partner that is already linked to invoices or other "
                    "business documents in Odoo to point to another legal entity."
                )
            )
        )
