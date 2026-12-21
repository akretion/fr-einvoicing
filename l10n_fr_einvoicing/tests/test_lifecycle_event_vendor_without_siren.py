# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest import mock

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged("post_install", "-at_install")
class TestLifecycleEventVendorWithoutSiren(AccountTestInvoicingCommon):
    """The life cycle events of a vendor bill need the SIREN of the vendor
    (CDAR MDT-129 with schemeID 0002, rule BR-FR-CDV-13/MDT-129-2).
    The network is never used: the sending of the events is mocked."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.foreign_vendor = cls.env["res.partner"].create(
            {
                "name": "Fictive Test SA",
                "is_company": True,
                "country_id": cls.env.ref("base.be").id,
                "vat": "BE0123456749",
            }
        )
        cls.french_vendor = cls.env["res.partner"].create(
            {
                "name": "Fictive Vendor SAS",
                "is_company": True,
                "country_id": cls.env.ref("base.fr").id,
                "vat": "FR86792377731",
            }
        )
        patcher = mock.patch.object(
            cls.env.registry["fr.einvoicing.event"], "_auto_process"
        )
        patcher.start()
        cls.addClassCleanup(patcher.stop)

    def _vendor_bill(self, vendor, with_flow=False):
        bill = self.init_invoice(
            "in_invoice",
            partner=vendor,
            amounts=[100],
            post=False,
            invoice_date=fields.Date.today(),
        )
        bill.ref = "TEST-0001"
        if with_flow:
            flow = (
                self.env["fr.einvoicing.flow"]
                .sudo()
                .create(
                    {
                        "direction": "in",
                        "type": "SupplierInvoice",
                        "syntax": "UBL",
                        "company_id": bill.company_id.id,
                        "identifier": "i_%d" % bill.id,
                        "state": "done",
                    }
                )
            )
            bill.fr_einvoicing_flow_id = flow
        return bill

    def _event_vals(self, bill, status="in_hand"):
        return {
            "move_id": bill.id,
            "company_id": bill.company_id.id,
            "status": status,
            "direction": "out",
        }

    def test_foreign_vendor_event_not_allowed(self):
        bill = self._vendor_bill(self.foreign_vendor)
        self.assertFalse(bill._fr_ctc_lifecycle_event_allowed())

    def test_french_vendor_event_allowed(self):
        bill = self._vendor_bill(self.french_vendor)
        self.assertEqual(bill._fr_ctc_vendor_siren(), "792377731")
        self.assertTrue(bill._fr_ctc_lifecycle_event_allowed())

    def test_foreign_vendor_manual_event_raises_and_creates_no_flow(self):
        bill = self._vendor_bill(self.foreign_vendor)
        flow_count = self.env["fr.einvoicing.flow"].search_count([])
        for status in ("in_hand", "approved", "payment_sent"):
            with self.assertRaises(UserError):
                self.env["fr.einvoicing.event"].sudo().create(
                    self._event_vals(bill, status)
                )
        with self.assertRaises(UserError):
            bill._fr_ctc_create_simple_event("in_hand")
        self.assertEqual(self.env["fr.einvoicing.flow"].search_count([]), flow_count)
        self.assertFalse(bill.fr_einvoicing_event_ids)

    def test_french_vendor_event_creates_flow(self):
        bill = self._vendor_bill(self.french_vendor)
        event = self.env["fr.einvoicing.event"].sudo().create(self._event_vals(bill))
        self.assertEqual(event.flow_id.direction, "out")
        self.assertEqual(event.flow_id.type, "SupplierInvoiceLC")
        self.assertEqual(event.flow_id.state, "created")

    def test_post_foreign_vendor_creates_no_approved_event(self):
        bill = self._vendor_bill(self.foreign_vendor, with_flow=True)
        self.assertTrue(self.company.fr_ctc_event_auto_send_approved)
        flow_count = self.env["fr.einvoicing.flow"].search_count([])
        bill.action_post()
        self.assertEqual(bill.state, "posted")
        self.assertFalse(bill.fr_einvoicing_event_ids)
        self.assertEqual(self.env["fr.einvoicing.flow"].search_count([]), flow_count)

    def test_post_french_vendor_creates_approved_event(self):
        bill = self._vendor_bill(self.french_vendor, with_flow=True)
        bill.action_post()
        self.assertEqual(bill.state, "posted")
        self.assertEqual(bill.fr_einvoicing_event_ids.mapped("status"), ["approved"])

    def _corrective_bill(self, vendor):
        """Receive the corrective bill of a draft bill of the same vendor."""
        previous = self._vendor_bill(vendor, with_flow=True)
        corrective = self._vendor_bill(vendor, with_flow=True)
        corrective.ref = "TEST-0002"
        corrective.invoice_type_code = "384"
        flow_vals = {"data_dict": {"BG-3": [{"BT-25": previous.ref}]}}
        result = {"logs": []}
        corrective._fr_ctc_in_invoice_import_post_process(flow_vals, result)
        return previous, corrective

    def test_corrective_bill_foreign_vendor_cancels_without_event(self):
        flow_count = self.env["fr.einvoicing.flow"].search_count([])
        previous, corrective = self._corrective_bill(self.foreign_vendor)
        self.assertEqual(previous.state, "cancel")
        self.assertFalse(previous.fr_einvoicing_event_ids)
        self.assertFalse(corrective.fr_einvoicing_event_ids)
        # only the two incoming flows of the bills, no life cycle flow
        self.assertEqual(
            self.env["fr.einvoicing.flow"].search_count([]), flow_count + 2
        )

    def test_corrective_bill_french_vendor_cancels_with_event(self):
        previous, _corrective = self._corrective_bill(self.french_vendor)
        self.assertEqual(previous.state, "cancel")
        self.assertEqual(
            previous.fr_einvoicing_event_ids.mapped("status"), ["cancelled"]
        )
