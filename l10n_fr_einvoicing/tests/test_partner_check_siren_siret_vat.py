# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import json

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install")
class TestFrIntrastatService(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.fr_country_id = cls.env.ref("base.fr").id
        cls.partner = cls.env["res.partner"].create(
            {
                "name": "Test partner",
                "is_company": True,
                "country_id": cls.env.ref("base.fr").id,
            }
        )

    def _set(self, siren=None, siret=None, vat=None):
        """Raw values, as left by migrated data (no constraint)"""
        identifiers = {
            key: value
            for key, value in (("FR_SIREN", siren), ("FR_SIRET", siret))
            if value
        }
        self.env.cr.execute(
            "UPDATE res_partner SET additional_identifiers=%s, vat=%s WHERE id=%s",
            (json.dumps(identifiers) if identifiers else None, vat, self.partner.id),
        )
        self.partner.invalidate_recordset()

    def _check(self, expected, siren=False, siret=False, vat=False):
        res = self.partner._fr_directory_check_siren_siret_vat()
        self.partner.invalidate_recordset()
        identifiers = self.partner.additional_identifiers or {}
        self.assertEqual(bool(res), expected)
        self.assertEqual(identifiers.get("FR_SIREN", False), siren)
        self.assertEqual(identifiers.get("FR_SIRET", False), siret)
        self.assertEqual(self.partner.vat, vat)

    def test_check_siren_siret_vat_remove_spaces_in_vat(self):
        self._set(vat="FR 86 792377731")
        self._check(False, vat="FR86792377731")

    def test_check_siren_siret_vat_bad_vat(self):
        self._set(vat="FR 87 792377999")
        self._check(True)

    def test_check_siren_siret_vat_bad_vat_but_valid_siren(self):
        self._set(vat="FR 87 792377731")
        self._check(True, siren="792377731")

    def test_check_siren_siret_vat_set_siren_from_siret(self):
        self._set(siret="79237773100023")
        self._check(True, siren="792377731", siret="79237773100023")

    def test_check_siren_siret_vat_bad_nic_checksum(self):
        self._set(siret="79237773100029")
        self._check(True, siren="792377731")

    def test_check_siren_siret_vat_bad_siren_checksum(self):
        self._set(siret="79237773900029")
        self._check(True)

    def test_check_siren_siret_vat_siret_of_another_siren(self):
        self._set(siren="662631639", siret="79237773100023")
        self._check(True, siren="662631639")

    def test_check_siren_siret_vat_inconsistent_vat(self):
        self._set(siren="792377731", siret="79237773100023", vat="fr 13 648670396")
        self._check(True, vat="FR13648670396")

    def test_check_siren_siret_vat_bad_siret(self):
        self._set(siren="792377731", siret="7923777310002")
        self._check(True, siren="792377731")

    def test_check_siren_siret_vat_spaces_siren(self):
        self._set(siren="  ", siret="79237773100023")
        self._check(True, siren="792377731", siret="79237773100023")

    def test_check_siren_siret_vat_spaces_siret(self):
        self._set(siren="792377731", siret="  ")
        self._check(False, siren="792377731")

    def test_check_siren_siret_vat_all_spaces(self):
        self._set(siren="  ", siret="  ", vat="  ")
        self._check(False)

    def test_check_vat_slash(self):
        self._set(siren="792377731", siret="792377731*****", vat=" / ")
        self._check(False, siren="792377731", siret="792377731*****", vat="/")

    def test_check_siren_siret_all_ok(self):
        self._set(siren="792377731", siret="79237773100023", vat="FR 86 792377731")
        self._check(
            False, siren="792377731", siret="79237773100023", vat="FR86792377731"
        )

    def test_check_siren_siret_superpdp(self):
        self._set(siren="000000001", siret="000000001*****", vat="FR42000000001")
        self._check(
            False, siren="000000001", siret="000000001*****", vat="FR42000000001"
        )

    def test_full_wizard(self):
        self._set(siren="792377731", siret="792377731*****", vat="FR63763983269")
        action = self.env["res.config.settings"].fr_ctc_check_siren_siret_vat_button()
        self.assertEqual(action["type"], "ir.actions.client")
        self.assertEqual(action["params"]["type"], "warning")
        self.partner.invalidate_recordset()
        self.assertFalse(self.partner.additional_identifiers)
        self.assertEqual(self.partner.vat, "FR63763983269")
