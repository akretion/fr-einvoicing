# Copyright 2026 Altixia
# @author Claude Perrin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Check « SIREN/SIRET/VAT » of the e-invoicing settings: a value proved wrong is
emptied, its old value posted first in the chatter; the cases that are not errors
are left alone; the button never fails."""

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
        cls.foreign_vat = next((v for v in FOREIGN_VATS if vat_is_valid(v)), False)

    def _set(self, **values):
        """Raw values, as left by the Odoo 14 data (no constraint, no compute)"""
        columns = ", ".join(f"{name}=%s" for name in values)
        self.env.cr.execute(
            f"UPDATE res_partner SET {columns} WHERE id=%s",
            (*values.values(), self.partner.id),
        )
        self.partner.invalidate_recordset(list(values))

    def _identifiers(self):
        p = self.partner
        return p.siren, p.nic, p.siret, p.vat

    def _check(self, partner=None):
        partner = partner or self.partner
        before = set(self.partner.message_ids.ids)
        res = partner._fr_directory_check_siren_siret_vat()
        self.partner.invalidate_recordset()
        posted = self.partner.message_ids.filtered(lambda m: m.id not in before)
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
        """Establishment in France of a foreign company (l10n_fr_einvoicing emptied
        the VAT)"""
        self._set(siren=SIREN, nic=NIC, siret=SIREN + NIC, vat=self.foreign_vat)
        res, posted = self._check()
        self.assertFalse(res)
        self.assertEqual(posted, [])
        self.assertEqual(
            self._identifiers(), (SIREN, NIC, SIREN + NIC, self.foreign_vat)
        )

    def test_state_siren_with_vat_of_the_ministry(self):
        """SIREN of the State (Chorus Pro) with the VAT of a ministry
        (l10n_fr_einvoicing emptied the SIREN)"""
        self._set(siren=STATE_SIREN, nic=None, siret=STATE_SIREN + "*****")
        self._set(vat=OTHER_FR_VAT)
        res, posted = self._check()
        self.assertFalse(res)
        self.assertEqual(posted, [])
        self.assertEqual(
            self._identifiers(),
            (STATE_SIREN, False, STATE_SIREN + "*****", OTHER_FR_VAT),
        )

    def test_state_siren_with_vat_in_small_letters(self):
        """Same, VAT in small letters: l10n_fr_siret refuses to write it, the button
        does not fail and nothing is reported"""
        self._set(siren=STATE_SIREN, nic=None, siret=STATE_SIREN + "*****")
        self._set(vat=OTHER_FR_VAT.lower())
        res, posted = self._check()
        self.assertFalse(res)
        self.assertEqual(posted, [])
        self.assertEqual(self.partner.siren, STATE_SIREN)

    def test_masked_siret_without_nic_is_left_alone(self):
        """SIREN without NIC (SIRET « 792377731***** », as in 14): l10n_fr_einvoicing
        rewrote it and listed the partner at every run"""
        self._set(siren=SIREN, nic=None, siret=SIREN + "*****", vat=VAT_OF_SIREN)
        for _run in range(2):
            res, posted = self._check()
            self.assertFalse(res)
            self.assertEqual(posted, [])
        self.assertEqual(
            self._identifiers(), (SIREN, False, SIREN + "*****", VAT_OF_SIREN)
        )

    def test_unchecked_vat_is_emptied(self):
        """A tax number python-stdnum cannot check is emptied, as in
        l10n_fr_einvoicing, its old value posted"""
        self._set(siren=None, nic=None, siret=None, vat=UNCHECKED_VAT)
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, UNCHECKED_VAT)
        self.assertFalse(self.partner.vat)

    def test_vat_in_small_letters_with_spaces_is_normalised(self):
        self._set(siren=SIREN, nic=NIC, siret=SIREN + NIC, vat="fr 86 792 377 731")
        res, posted = self._check()
        self.assertFalse(res)
        self.assertEqual(posted, [])
        self.assertEqual(self._identifiers(), (SIREN, NIC, SIREN + NIC, VAT_OF_SIREN))

    def test_vat_slash_and_spaces_only(self):
        self._set(vat=" / ")
        self.assertFalse(self._check()[0])
        self.assertEqual(self.partner.vat, "/")
        self._set(vat="   ")
        self.assertFalse(self._check()[0])
        self.assertFalse(self.partner.vat)

    def test_empty_siren_and_nic_filled_from_siret(self):
        """As in l10n_fr_einvoicing: filled, a message says so"""
        self._set(siren=None, nic=None, siret=SIREN + NIC)
        res, posted = self._check()
        self.assertTrue(res)
        self.assertEqual(len(posted), 1)
        self.assertNotIn(TRACE, posted[0])
        self.assertEqual(self._identifiers()[:3], (SIREN, NIC, SIREN + NIC))

    # Emptied, old values posted first

    def test_french_vat_of_another_siren_empties_the_siren(self):
        """SIREN and NIC emptied, VAT kept, as in l10n_fr_einvoicing, with the old
        values in the chatter"""
        self._set(siren=SIREN, nic=NIC, siret=SIREN + NIC, vat=OTHER_FR_VAT)
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, SIREN, NIC, SIREN + NIC, OTHER_FR_VAT)
        self.assertEqual(self._identifiers(), (False, False, False, OTHER_FR_VAT))
        # Nothing left to do at the next run
        self.assertEqual(self._check(), (False, []))

    def test_invalid_siren_is_emptied(self):
        self._set(siren="792377739", nic=None, siret="792377739*****")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "792377739")
        self.assertEqual(self._identifiers()[:3], (False, False, False))

    def test_invalid_nic_is_emptied(self):
        self._set(siren=SIREN, nic="00029", siret=SIREN + "00029")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "00029", SIREN + "00029")
        self.assertEqual(self._identifiers()[:3], (SIREN, False, SIREN + "*****"))

    def test_invalid_vat_is_emptied(self):
        self._set(siren=SIREN, nic=NIC, siret=SIREN + NIC, vat="FR87792377731")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "FR87792377731")
        self.assertEqual(self._identifiers(), (SIREN, NIC, SIREN + NIC, False))

    def test_invalid_vat_of_a_known_country_is_emptied(self):
        """InvalidComponent of a country python-stdnum checks: the number is wrong"""
        self._set(siren=None, nic=None, siret=None, vat="GBGD500")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "GBGD500")
        self.assertFalse(self.partner.vat)

    def test_invalid_french_vat_gives_its_siren(self):
        self._set(siren=None, nic=None, siret=None, vat="FR87792377731")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "FR87792377731", SIREN)
        self.assertEqual(self.partner.siren, SIREN)
        self.assertFalse(self.partner.vat)

    def test_valid_french_vat_alone_is_left_alone(self):
        """As in l10n_fr_einvoicing, the SIREN is not filled from a valid VAT"""
        self._set(siren=None, nic=None, siret=None, vat=VAT_OF_SIREN)
        self.assertEqual(self._check(), (False, []))
        self.assertFalse(self.partner.siren)

    def test_invalid_siret_without_siren_gives_its_siren(self):
        """As in l10n_fr_einvoicing, the SIREN is taken from the SIRET; the NIC part
        of the SIRET is lost, the old SIRET is posted"""
        self._set(siren=None, nic=None, siret=SIREN + "00029")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, SIREN + "00029")
        self.assertEqual(len(posted), 2)
        self.assertEqual(self._identifiers()[:3], (SIREN, False, SIREN + "*****"))

    def test_emptied_nic_is_not_filled_again_from_the_siret(self):
        """Invalid NIC next to a valid SIRET of the same SIREN: emptied, not taken
        again from the SIRET (as in l10n_fr_einvoicing)"""
        self._set(siren=SIREN, nic="00029", siret=SIREN + NIC)
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "00029")
        self.assertEqual(self._identifiers()[:3], (SIREN, False, SIREN + "*****"))
        self._set(siren=None, nic="00029", siret=SIREN + NIC)
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "00029")
        self.assertEqual(len(posted), 2)
        self.assertEqual(self._identifiers()[:3], (SIREN, False, SIREN + "*****"))

    def test_siret_of_spaces_only_is_computed_again(self):
        self._set(siren=SIREN, nic=NIC, siret="  ")
        res, posted = self._check()
        self.assertTrue(res)
        self.assertEqual(len(posted), 1)
        self.assertNotIn(TRACE, posted[0])
        self.assertEqual(self.partner.siret, SIREN + NIC)

    def test_nic_checked_with_the_siren_taken_from_the_siret(self):
        self._set(siren=None, nic="00029", siret=SIREN + "*****")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, "00029")
        self.assertEqual(self._identifiers()[:3], (SIREN, False, SIREN + "*****"))

    def test_trace_posted_before_the_write(self):
        """The old values are in the chatter when the SIREN is emptied"""
        self._set(siren=SIREN, nic=NIC, siret=SIREN + NIC, vat=OTHER_FR_VAT)
        partner_class = type(self.partner)
        write = partner_class.write
        seen = []

        def spy(records, vals):
            if records == self.partner and "siren" in vals:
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
        self.assertFalse(self.partner.siren)

    def test_siret_of_another_company_is_computed_again(self):
        """The SIRET never empties the SIREN: computed again from the SIREN and the
        NIC, its old value posted"""
        other_siret = _siret_of(OTHER_SIREN)
        self._set(siren=SIREN, nic=None, siret=other_siret)
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, other_siret)
        self.assertEqual(self._identifiers()[:3], (SIREN, False, SIREN + "*****"))
        self._set(nic=NIC, siret=other_siret)
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, other_siret)
        self.assertEqual(self._identifiers()[:3], (SIREN, NIC, SIREN + NIC))

    # Out of date SIRET: computed again, the SIREN is kept

    def test_out_of_date_siret_keeps_the_siren(self):
        """Invalid SIRET with the right SIREN, no NIC: l10n_fr_einvoicing wrote the
        SIREN again; the SIRET is computed again, its old value posted"""
        self._set(siren=SIREN, nic=None, siret=SIREN + "00029")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, SIREN + "00029")
        self.assertEqual(self._identifiers()[:3], (SIREN, False, SIREN + "*****"))

    def test_masked_siret_of_another_siren_keeps_the_siren(self):
        """l10n_fr_einvoicing replaced the SIREN by the one of the SIRET"""
        self._set(siren=SIREN, nic=None, siret=OTHER_SIREN + "*****")
        res, posted = self._check()
        self.assertTrue(res)
        self._assert_trace(posted, OTHER_SIREN + "*****")
        self.assertEqual(self._identifiers()[:3], (SIREN, False, SIREN + "*****"))

    # The button never fails

    def test_refused_write_is_reported(self):
        """State SIREN, VAT of a ministry and invalid NIC: l10n_fr_siret refuses to
        empty the NIC; nothing changes, the refusal is reported once"""
        self._set(siren=STATE_SIREN, nic="00029", siret=STATE_SIREN + "00029")
        self._set(vat=OTHER_FR_VAT)
        res, posted = self._check()
        self.assertTrue(res)
        self.assertEqual(len(posted), 1)
        self.assertIn("l10n_fr_siret", posted[0])
        self.assertNotIn(TRACE, posted[0])
        self.assertEqual(self.partner.nic, "00029")
        res, posted = self._check()
        self.assertTrue(res)
        self.assertEqual(posted, [])

    def test_trace_in_french(self):
        if not self.env["res.lang"]._lang_get("fr_FR"):
            self.skipTest("fr_FR is not installed")
        self._set(siren=SIREN, nic=NIC, siret=SIREN + NIC, vat=OTHER_FR_VAT)
        res, posted = self._check(self.partner.with_context(lang="fr_FR"))
        self.assertTrue(res)
        self.assertEqual(len(posted), 1)
        self.assertIn("SIREN et NIC vidés", posted[0])
        self.assertIn("à remettre si besoin", posted[0])
        self.assertIn(SIREN, posted[0])
