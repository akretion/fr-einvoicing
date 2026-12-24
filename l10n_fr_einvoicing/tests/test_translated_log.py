# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest import skip

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install")
class TestTranslatedLog(TransactionCase):
    """The sentences of the FR e-invoicing log go through the translation
    engine: they are written in the language of the user, with named
    parameters."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.env["res.lang"]._activate_lang("fr_FR")
        modules = cls.env["ir.module.module"].search(
            [("name", "=", "l10n_fr_einvoicing")]
        )
        modules._update_translations(["fr_FR"])
        cls.flow = cls.env["fr.einvoicing.flow"].create(
            {
                "company_id": cls.env.company.id,
                "direction": "in",
                "type": "SupplierInvoice",
            }
        )

    def _generate_log(self, lang):
        result = {"logs": []}
        self.flow.with_context(lang=lang)._generate(result)
        self.assertEqual(len(result["logs"]), 1)
        return result["logs"][0]

    def test_flow_log_in_english(self):
        log_type, msg = self._generate_log("en_US")
        self.assertEqual(log_type, "info")
        self.assertEqual(
            msg,
            f"Skipping generation of flow {self.flow.display_name} "
            f"ID {self.flow.id} because its direction is in",
        )

    def test_flow_log_in_french(self):
        log_type, msg = self._generate_log("fr_FR")
        self.assertEqual(log_type, "info")
        self.assertEqual(
            msg,
            f"Génération du flux {self.flow.display_name} "
            f"ID {self.flow.id} ignorée car son sens est in",
        )

    def test_flow_log_in_html_journal(self):
        result = {
            "logs": [],
            "log_type": "flow_generate",
            "company_id": self.env.company.id,
        }
        self.flow.with_context(lang="fr_FR")._generate(result)
        log = self.env["fr.einvoicing.log"]._create_log(result)
        self.assertIn("ignorée car son sens est in", log.logs)

    @skip("_fr_directory_check_siren_siret_vat is not ported to Odoo 20 yet")
    def test_vat_without_fr_prefix_message_in_french(self):
        partner = self.env["res.partner"].create(
            {
                "name": "Test partner",
                "is_company": True,
                "country_id": self.env.ref("base.fr").id,
            }
        )
        self.env.cr.execute(
            "UPDATE res_partner SET vat='BE0123456749', siren='792377731' WHERE id=%s",
            (partner.id,),
        )
        partner.invalidate_recordset(["vat", "siren"])
        partner.with_context(lang="fr_FR")._fr_directory_check_siren_siret_vat()
        self.assertFalse(partner.vat)
        body = " ".join(partner.message_ids.mapped("body"))
        self.assertIn("a un SIREN valide (792377731) mais son numéro de TVA", body)
        self.assertIn("(BE0123456749) ne commence pas par 'FR'", body)

    def test_peppol_status_selection_is_translated(self):
        selection = dict(
            self.env["fr.directory.line"]
            .with_context(lang="fr_FR")
            ._peppol_status_selection()
        )
        self.assertEqual(selection["ok"], "OK")
        self.assertEqual(selection["not_present"], "Pas dans PEPPOL")
