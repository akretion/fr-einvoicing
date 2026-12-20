# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

PEPPOL_BIS3 = "urn:fdc:peppol.eu:2017:poacc:billing:01:1.0"


@tagged("post_install", "-at_install")
class TestBusinessProcessType(TransactionCase):
    """BT-23 of a vendor bill received by PEPPOL.

    A bill sent over the PEPPOL network carries the profile
    'urn:fdc:peppol.eu:2017:poacc:billing:01:1.0' in BT-23 instead of
    B1, S1, M1... It was refused by the selection of the field
    business_process_type and the reception of the flow failed.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.import_obj = cls.env["account.invoice.import"]
        cls.company_dict = {"country_code": "FR"}
        cls.journal = cls.env["account.journal"].create(
            {
                "name": "Vendor bills test BT-23",
                "code": "BT23",
                "type": "purchase",
                "company_id": cls.env.company.id,
            }
        )

    def _new_import_config(self):
        return {"logs": []}

    def test_peppol_bis3_value_is_accepted_and_sent_back_as_is(self):
        partner = self.env["res.partner"].create({"name": "PEPPOL supplier"})
        move = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": self.journal.id,
                "partner_id": partner.id,
                "business_process_type": f"fr_{PEPPOL_BIS3}",
            }
        )
        self.assertEqual(move.business_process_type, f"fr_{PEPPOL_BIS3}")
        # the value is written back in BT-23 without its country prefix
        self.assertEqual(move._prepare_bt23({}), PEPPOL_BIS3)

    def test_peppol_bis3_in_the_import(self):
        import_config = self._new_import_config()
        bpt = self.import_obj._prepare_business_process_type(
            {"BT-23": PEPPOL_BIS3}, self.company_dict, import_config
        )
        self.assertEqual(bpt, f"fr_{PEPPOL_BIS3}")
        self.assertFalse(import_config["logs"])

    def test_french_business_process_still_accepted(self):
        import_config = self._new_import_config()
        bpt = self.import_obj._prepare_business_process_type(
            {"BT-23": "S1"}, self.company_dict, import_config
        )
        self.assertEqual(bpt, "fr_S1")
        self.assertFalse(import_config["logs"])

    def test_unknown_value_does_not_make_the_import_fail(self):
        import_config = self._new_import_config()
        bpt = self.import_obj._prepare_business_process_type(
            {"BT-23": "urn:example:not-supported"}, self.company_dict, import_config
        )
        self.assertFalse(bpt)
        self.assertEqual(len(import_config["logs"]), 1)
        level, msg = import_config["logs"][0]
        self.assertEqual(level, "warning")
        self.assertIn("urn:example:not-supported", msg)

    def test_nothing_to_do(self):
        import_config = self._new_import_config()
        self.assertFalse(
            self.import_obj._prepare_business_process_type(
                {}, self.company_dict, import_config
            )
        )
        # not a French company: the field is not set
        self.assertFalse(
            self.import_obj._prepare_business_process_type(
                {"BT-23": PEPPOL_BIS3}, {"country_code": "BE"}, import_config
            )
        )
        self.assertFalse(import_config["logs"])
