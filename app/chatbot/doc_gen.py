import os
from datetime import date
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from flask import current_app

from app.pdf_fonts import ensure_fonts_registered, FONT_REGULAR, FONT_BOLD


def _base_doc(story_builder_fn, filename: str, society=None) -> str:
    ensure_fonts_registered()  # so ₹ and any non-ASCII text render correctly

    cfg = current_app.config
    out_dir = os.path.join(cfg["UPLOAD_FOLDER"], "documents")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, filename)

    brand = society.branding(cfg) if society else {
        "name": cfg["SOCIETY_NAME"], "address": cfg["SOCIETY_ADDRESS"], "reg_no": cfg["SOCIETY_REG_NO"],
    }

    styles = getSampleStyleSheet()
    for style_name in styles.byName:
        style_obj = styles[style_name]
        if not hasattr(style_obj, "fontName"):
            continue  # skip non-paragraph styles (e.g. 'Bullet', a ListStyle)
        is_bold = "Bold" in style_obj.fontName or style_name.startswith("Heading") or style_name == "Title"
        style_obj.fontName = FONT_BOLD if is_bold else FONT_REGULAR

    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm,
                             topMargin=18 * mm, bottomMargin=18 * mm)
    story = story_builder_fn(styles, brand)
    doc.build(story)
    return path


def _address_line(brand):
    parts = [p for p in [brand.get("address"), f"Reg. No: {brand['reg_no']}" if brand.get("reg_no") else None] if p]
    return " | ".join(parts) if parts else ""


def generate_agm_notice(meeting_date, meeting_time, venue, agenda_items, notice_no, society=None) -> str:
    def build(styles, brand):
        title = ParagraphStyle("T", parent=styles["Title"], fontSize=15)
        story = [
            Paragraph(brand["name"], title),
            Paragraph(_address_line(brand), styles["Normal"]),
            Spacer(1, 8 * mm),
            Paragraph(f"<b>NOTICE OF ANNUAL GENERAL MEETING</b>", styles["Heading1"]),
            Paragraph(f"Notice No: {notice_no} | Date of Issue: {date.today().strftime('%d-%b-%Y')}",
                      styles["Normal"]),
            Spacer(1, 6 * mm),
            Paragraph(
                f"Notice is hereby given, in accordance with Section 75 of the Maharashtra "
                f"Co-operative Societies Act, 1960 and the Society's Bye-laws, that the Annual "
                f"General Meeting (AGM) of the members of the Society will be held as follows:",
                styles["Normal"],
            ),
            Spacer(1, 4 * mm),
            Table(
                [["Date", meeting_date], ["Time", meeting_time], ["Venue", venue]],
                colWidths=[30 * mm, 120 * mm],
                style=TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.lightgrey), ("FONTSIZE", (0, 0), (-1, -1), 10)]),
            ),
            Spacer(1, 6 * mm),
            Paragraph("<b>AGENDA</b>", styles["Heading3"]),
        ]
        for i, item in enumerate(agenda_items, 1):
            story.append(Paragraph(f"{i}. {item}", styles["Normal"]))
        story.append(Spacer(1, 10 * mm))
        story.append(Paragraph("By Order of the Managing Committee", styles["Normal"]))
        story.append(Paragraph("Hon. Secretary", styles["Normal"]))
        return story

    return _base_doc(build, f"AGM_Notice_{notice_no}.pdf", society=society)


def generate_noc(flat_display, owner_name, purpose, noc_no, society=None) -> str:
    def build(styles, brand):
        title = ParagraphStyle("T", parent=styles["Title"], fontSize=15)
        story = [
            Paragraph(brand["name"], title),
            Paragraph(_address_line(brand), styles["Normal"]),
            Spacer(1, 8 * mm),
            Paragraph("<b>NO OBJECTION CERTIFICATE</b>", styles["Heading1"]),
            Paragraph(f"NOC No: {noc_no} | Date: {date.today().strftime('%d-%b-%Y')}", styles["Normal"]),
            Spacer(1, 6 * mm),
            Paragraph(
                f"This is to certify that the Managing Committee of {brand['name']} has "
                f"<b>NO OBJECTION</b> to Mr./Mrs. <b>{owner_name}</b>, owner/member of Flat/Shop "
                f"No. <b>{flat_display}</b>, for the purpose of: <b>{purpose}</b>.",
                styles["Normal"],
            ),
            Spacer(1, 4 * mm),
            Paragraph(
                "This certificate is issued on the express understanding that the member has "
                "no outstanding maintenance dues as on the date of issue, and is valid subject "
                "to compliance with the Society's Bye-laws and the Maharashtra Co-operative "
                "Societies Act, 1960.",
                styles["Normal"],
            ),
            Spacer(1, 10 * mm),
            Paragraph("For and on behalf of the Managing Committee,", styles["Normal"]),
            Paragraph("Hon. Secretary / Chairman", styles["Normal"]),
        ]
        return story

    return _base_doc(build, f"NOC_{noc_no}.pdf", society=society)


def generate_defaulter_letter(flat_display, owner_name, balance_due, bill_numbers, letter_no, society=None) -> str:
    def build(styles, brand):
        title = ParagraphStyle("T", parent=styles["Title"], fontSize=15)
        story = [
            Paragraph(brand["name"], title),
            Paragraph(_address_line(brand), styles["Normal"]),
            Spacer(1, 8 * mm),
            Paragraph("<b>DEFAULTER / DUES REMINDER LETTER</b>", styles["Heading1"]),
            Paragraph(f"Ref: {letter_no} | Date: {date.today().strftime('%d-%b-%Y')}", styles["Normal"]),
            Spacer(1, 6 * mm),
            Paragraph(f"To,<br/>Mr./Mrs. {owner_name}<br/>Flat/Shop No. {flat_display}", styles["Normal"]),
            Spacer(1, 6 * mm),
            Paragraph(
                f"Dear Member,<br/><br/>"
                f"As per our records, an amount of <b>₹{balance_due:,.2f}</b> is outstanding "
                f"against your flat/shop towards maintenance charges (Bill No(s): "
                f"{', '.join(bill_numbers)}), inclusive of arrears and late fee as per "
                f"Bye-law 71 of the Society's Bye-laws.",
                styles["Normal"],
            ),
            Spacer(1, 4 * mm),
            Paragraph(
                "You are requested to clear the outstanding dues within 15 days of receipt of "
                "this letter, failing which the Managing Committee shall be constrained to take "
                "further action as permitted under the Maharashtra Co-operative Societies Act, "
                "1960, including but not limited to restriction of amenities and recovery "
                "proceedings before the Co-operative Court.",
                styles["Normal"],
            ),
            Spacer(1, 10 * mm),
            Paragraph("For and on behalf of the Managing Committee,", styles["Normal"]),
            Paragraph("Hon. Secretary / Treasurer", styles["Normal"]),
        ]
        return story

    return _base_doc(build, f"Defaulter_Letter_{letter_no}.pdf", society=society)
