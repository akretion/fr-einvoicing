# Copyright 2026 Akretion France (https://www.akretion.com/)
# @author: Alexis de Lattre <alexis.delattre@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import io
import logging

from odoo import api, models
from odoo.tools.pdf import OdooPdfFileReader, OdooPdfFileWriter

logger = logging.getLogger(__name__)


class AccountMoveSend(models.AbstractModel):
    _inherit = "account.move.send"

    @api.model
    def _hook_invoice_document_after_pdf_report_render(self, move, invoice_data):
        # This method is defined in the account module as an empty method
        # it is inherited in account_edi_ubl_cii to convert the PDF to factur-x
        # We don't call super() because we want to skip the implementation
        # of the module account_edi_ubl_cii
        invoice_format = move._get_pdf_invoice_format()
        if (
            invoice_format
            and not self.env.context.get("regular_pdf_invoice")
            and invoice_data["pdf_report"].report_type == "qweb-pdf"
        ):
            pdf_values = (
                (
                    not self.env.context.get("custom_template_facturx")
                    and move.invoice_pdf_report_id
                )
                or invoice_data.get("pdf_attachment_values")
                or invoice_data["proforma_pdf_attachment_values"]
            )
            pdf_bytesio = io.BytesIO(pdf_values["raw"])
            # Hack needed for qweb reports because wkhtmltopdf is unable to
            # produce valid PDF/A and we need valid PDF/A as input to the factur-x
            # lib in order to produce valid PDF/A3 as output
            odoo_reader = OdooPdfFileReader(pdf_bytesio)
            odoo_writer = OdooPdfFileWriter()
            odoo_writer.cloneReaderDocumentRoot(odoo_reader)
            try:
                # Call native method from odoo/tools/pdf/__init__.py
                # That's where the dirty work is located
                # This method requires the 'fonttools' python lib
                # pip install fonttools
                odoo_writer.convert_to_pdfa()
            except Exception as err:
                logger.warning(f"Failure in PDF/A conversion: {err}")
            metadata_dict = move._qweb_pdfa_prepare_metadata()
            logger.debug(f"metadata_dict={metadata_dict}")
            odoo_writer.add_file_metadata(
                move._qweb_pdfa_generate_xmp_bytes(metadata_dict)
            )
            move._qweb_pdfa_generate_txt_metadata(metadata_dict, odoo_writer)
            pdfa_bytesio = io.BytesIO()
            odoo_writer.write(pdfa_bytesio)
            move._regular_pdf_invoice_to_en16931_pdf_invoice(
                pdfa_bytesio, invoice_format
            )
            pdf_values["raw"] = pdfa_bytesio.getvalue()
            pdf_bytesio.close()
            pdfa_bytesio.close()
            logger.info(
                f"Qweb invoice {move.display_name} has been converted "
                f"to {invoice_format} by community implementation"
            )
        return
