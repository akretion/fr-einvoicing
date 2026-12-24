# Copyright 2026 Altixia
# @author Claude Perrin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Check « SIREN/SIRET/VAT » of the e-invoicing settings: a value proved wrong is
emptied, its old value posted first in the chatter; the cases that are not errors
are left alone; the button never fails."""

import json
from unittest.mock import patch

from stdnum.fr.siren import is_valid as siren_is_valid
from stdnum.fr.siret import is_valid as siret_is_valid
from stdnum.vatin import is_valid as vat_is_valid

from odoo.tests import TransactionCase, tagged
from odoo.tools import html2plaintext

# SIREN of the French State (Chorus Pro)
STATE_SIREN = "110002011"
SIREN = "792377731"
NIC = "00023"
VAT_OF_SIREN = "FR86792377731"
OTHER_SIREN = "648670396"
OTHER_FR_VAT = "FR13648670396"
# Valid VAT numbers of other countries (the first valid one is used)
FOREIGN_VATS = ("LU26375245", "NL000099998B57", "BE0477472701", "DE129274202")
# Tax number that python-stdnum cannot check (no country code)
UNCHECKED_VAT = "123456789"
TRACE = "to restore if needed"


def _siret_of(siren):
    return next(
        siren + f"{n:05d}" for n in range(1, 100) if siret_is_valid(siren + f"{n:05d}")
    )


@tagged("post_install", "-at_install")
class TestPartnerCheckSirenSiretVatTrace(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.partner = cls.env["res.partner"].create(
            {
                "name": "Essai contrôle SIREN",
                "is_company": True,
                "country_id": cls.env.ref("base.fr").id,
            }
        )
        cls.env["res.lang"]._activate_lang("fr_FR")
        modules = cls.env["ir.module.module"].search(
            [("name", "=", "l10n_fr_einvoicing")]
        )
        modules._update_translations(["fr_FR"])
        cls.foreign_vat = next((v for v in FOREIGN_VATS if vat_is_valid(v)), False)

    def _set(self, **values):
        """Raw values, as left by migrated data (no constraint, no compute).
        Only the given values are changed."""
        identifiers = dict(self.partner.additional_identifiers or {})
        for name, key in (("siren", "FR_SIREN"), ("siret", "FR_SIRET")):
            if name in values:
                identifiers.pop(key, None)
                if values[name]:
                    identifiers[key] = values[name]
        identifiers.update(values.get("others", {}))
        self.env.cr.execute(
            "UPDATE res_partner SET additional_identifiers=%s, vat=%s WHERE id=%s",
            (
                json.dumps(identifiers) if identifiers else None,
                values.get("vat", self.partner.vat) or None,
                self.partner.id,
            ),
        )
        self.partner.invalidate_recordset()

    def _identifiers(self):
        identifiers = self.partner.additional_identifiers or {}
        return (
            identifiers.get("FR_SIREN", False),
            identifiers.get("FR_SIRET", False),
            self.partner.vat,
        )

    def _check(self, partner=None):
        partner = partner or self.partner
        before = set(self.partner.message_ids.ids)
        res = partner._fr_directory_check_siren_siret_vat()
        self.partner.invalidate_recordset()
        # The tracking messages of Odoo (routing endpoint) are not those of the check
        posted = self.partner.message_ids.filtered(
            lambda m: m.id not in before and m.message_type != "tracking"
        )
        return res, [html2plaintext(m.body) for m in posted]

    def _assert_trace(self, posted, *old_values):
        traces = [body for body in posted if TRACE in body]
        self.assertEqual(len(traces), 1, posted)
        for value in old_values:
            self.assertIn(value, traces[0])

    def test_preconditions(self):
        self.assertTrue(self.foreign_vat, "no valid foreign VAT number in the list")
        self.assertTrue(siren_is_valid(STATE_SIREN))
        self.assertTrue(vat_is_valid(VAT_OF_SIREN))
        self.assertTrue(vat_is_valid(OTHER_FR_VAT))
        self.assertFalse(vat_is_valid(UNCHECKED_VAT))
        self.assertFalse(vat_is_valid("FR87792377731"))

    # Not emptied, no alert

    def test_foreign_vat_next_to_french_siren_is_kept(self):
        """Establishment in France of a foreign company"""
        self._set(siren=SIREN, siret=SIREN + NIC, vat=self.foreign_vat)
        self.assertEqual(self._check(), (False, []))
        self.assertEqual(self._identifiers(), (SIREN, SIREN + NIC, self.foreign_vat))

    def test_state_siren_with_vat_of_the_ministry(self):
        """SIREN of the State (Chorus Pro) with the VAT of a ministry"""
        self._set(siren=STATE_SIREN, siret=STATE_SIREN + "*****", vat=OTHER_FR_VAT)
        self.assertEqual(self._check(), (False, []))
        self.assertEqual(
            self._identifiers(), (STATE_SIREN, STATE_SIREN + "*****", OTHER_FR_VAT)
        )

    def test_state_siren_with_vat_in_small_letters(self):
        self._set(siren=STATE_SIREN, vat=OTHER_FR_VAT.lower())
        self.assertEqual(self._check(), (False, []))
        self.assertEqual(self._identifiers(), (STATE_SIREN, False, OTHER_FR_VAT))

    def test_masked_siret_without_nic_is_left_alone(self):
        self._set(siren=SIREN, siret=SIREN + "*****", vat=VAT_OF_SIREN)
        for _run in range(2):
            self.assertEqual(self._check(), (False, []))
        self.assertEqual(self._identifiers(), (SIREN, SIREN + "*****", VAT_OF_SIREN))

    def test_unchecked_vat_is_emptied(self):
        """A tax number python-stdnum cannot check is emptied, its old value
        posted"""
        self._set(vat=UNCHECKED_VAT)
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, UNCHECKED_VAT)
        self.assertFalse(self.partner.vat)

    def test_vat_in_small_letters_with_spaces_is_normalised(self):
        self._set(siren=SIREN, siret=SIREN + NIC, vat="fr 86 792 377 731")
        self.assertEqual(self._check(), (False, []))
        self.assertEqual(self._identifiers(), (SIREN, SIREN + NIC, VAT_OF_SIREN))

    def test_vat_slash_and_spaces_only(self):
        self._set(vat=" / ")
        self.assertFalse(self._check()[0])
        self.assertEqual(self.partner.vat, "/")
        self._set(vat="   ")
        self.assertFalse(self._check()[0])
        self.assertFalse(self.partner.vat)

    def test_empty_siren_filled_from_siret(self):
        self._set(siret=SIREN + NIC)
        res, posted = self._check()
        self.assertTrue(res)
        self.assertEqual(len(posted), 1)
        self.assertNotIn(TRACE, posted[0])
        self.assertEqual(self._identifiers()[:2], (SIREN, SIREN + NIC))

    def test_empty_siren_filled_from_masked_siret(self):
        self._set(siret=SIREN + "*****")
        res, posted = self._check()
        self.assertTrue(res)
        self.assertEqual(len(posted), 1)
        self.assertNotIn(TRACE, posted[0])
        self.assertEqual(self._identifiers()[:2], (SIREN, False))

    # Emptied, old values posted first

    def test_french_vat_of_another_siren_empties_the_siren(self):
        self._set(siren=SIREN, siret=SIREN + NIC, vat=OTHER_FR_VAT)
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, SIREN, SIREN + NIC, OTHER_FR_VAT)
        self.assertEqual(self._identifiers(), (False, False, OTHER_FR_VAT))
        # Nothing left to do at the next run
        self.assertEqual(self._check(), (False, []))

    def test_invalid_siren_is_emptied(self):
        self._set(siren="792377739", siret="792377739*****")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "792377739")
        self.assertEqual(self._identifiers()[:2], (False, False))

    def test_invalid_siret_is_emptied(self):
        self._set(siren=SIREN, siret=SIREN + "00029")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, SIREN + "00029")
        self.assertEqual(self._identifiers()[:2], (SIREN, False))

    def test_invalid_vat_is_emptied(self):
        self._set(siren=SIREN, siret=SIREN + NIC, vat="FR87792377731")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "FR87792377731")
        self.assertEqual(self._identifiers(), (SIREN, SIREN + NIC, False))

    def test_invalid_vat_of_a_known_country_is_emptied(self):
        self._set(vat="GBGD500")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "GBGD500")
        self.assertFalse(self.partner.vat)

    def test_invalid_french_vat_gives_its_siren(self):
        self._set(vat="FR87792377731")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "FR87792377731")
        self.assertEqual(self._identifiers(), (SIREN, False, False))

    def test_valid_french_vat_alone_is_left_alone(self):
        self._set(vat=VAT_OF_SIREN)
        self.assertEqual(self._check(), (False, []))
        self.assertEqual(self._identifiers(), (False, False, VAT_OF_SIREN))

    def test_invalid_siret_without_siren_gives_its_siren(self):
        self._set(siret=SIREN + "00029")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, SIREN + "00029")
        self.assertEqual(len(posted), 2)
        self.assertEqual(self._identifiers()[:2], (SIREN, False))

    def test_siret_of_spaces_only_is_removed(self):
        self._set(siren=SIREN, siret="  ")
        self.assertEqual(self._check(), (False, []))
        self.assertEqual(self._identifiers()[:2], (SIREN, False))

    def test_trace_posted_before_the_write(self):
        """The old values are in the chatter when the SIREN is emptied"""
        self._set(siren=SIREN, siret=SIREN + NIC, vat=OTHER_FR_VAT)
        partner_class = type(self.partner)
        write = partner_class.write
        seen = []

        def spy(records, vals):
            if records == self.partner and "additional_identifiers" in vals:
                seen.append(
                    any(
                        TRACE in html2plaintext(body)
                        for body in records.message_ids.mapped("body")
                    )
                )
            return write(records, vals)

        with patch.object(partner_class, "write", spy):
            self._check()
        self.assertEqual(seen, [True])
        self.assertEqual(self._identifiers()[:2], (False, False))

    def test_siret_of_another_company_is_emptied(self):
        """The SIRET never empties the SIREN"""
        other_siret = _siret_of(OTHER_SIREN)
        self._set(siren=SIREN, siret=other_siret)
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, other_siret)
        self.assertEqual(self._identifiers()[:2], (SIREN, False))

    def test_masked_siret_of_another_siren_keeps_the_siren(self):
        self._set(siren=SIREN, siret=OTHER_SIREN + "*****")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, OTHER_SIREN + "*****")
        self.assertEqual(self._identifiers()[:2], (SIREN, False))

    def test_other_identifiers_are_kept(self):
        self._set(siren=SIREN, siret=SIREN + "00029", others={"FR_CTC": SIREN})
        self.assertTrue(self._check()[0])
        self.assertEqual(self.partner.additional_identifiers.get("FR_CTC"), SIREN)

    # The button never fails

    def test_refused_write_is_reported(self):
        """Another identifier of the partner is invalid: Odoo refuses to write
        the identifiers; nothing changes, the refusal is reported once"""
        self._set(siren=SIREN, siret=SIREN + "00029", others={"BE_EN": "1"})
        res, posted = self._check()
        self.assertTrue(res)
        self.assertEqual(len(posted), 1)
        self.assertIn("Odoo refuses it", posted[0])
        self.assertNotIn(TRACE, posted[0])
        self.assertEqual(self._identifiers()[:2], (SIREN, SIREN + "00029"))
        res, posted = self._check()
        self.assertTrue(res)
        self.assertEqual(posted, [])

    def test_trace_in_french(self):
        self._set(siren=SIREN, siret=SIREN + NIC, vat=OTHER_FR_VAT)
        res, posted = self._check(self.partner.with_context(lang="fr_FR"))
        self.assertTrue(res)
        self.assertEqual(len(posted), 1)
        self.assertIn("SIREN et SIRET vidés", posted[0])
        self.assertIn("à remettre si besoin", posted[0])
        self.assertIn(SIREN, posted[0])
