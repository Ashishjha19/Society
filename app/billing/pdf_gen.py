import os
import io
import qrcode
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.platypus import (
    SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from flask import current_app

from app.pdf_fonts import ensure_fonts_registered, FONT_REGULAR, FONT_BOLD


def _upi_qr_image(vpa: str, payee_name: str, amount: float, note: str) -> Image:
    upi_uri = f"upi://pay?pa={vpa}&pn={payee_name.replace(' ', '%20')}&am={amount:.2f}&cu=INR&tn={note}"
    qr = qrcode.QRCode(box_size=6, border=2)
    qr.add_data(upi_uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return Image(buf, width=32 * mm, height=32 * mm)


def generate_bill_pdf(bill, output_dir=None) -> str:
    """Renders `bill` (app.models.Bill, with .flat and .flat.society loaded)
    to a PDF file and returns the absolute file path. Branding (name,
    address, reg no, logo, UPI VPA) is taken from the bill's own Society —
    each society's bills look like their own, not a shared global template."""
    ensure_fonts_registered()  # so ₹ renders correctly instead of a missing-glyph box

    cfg = current_app.config
    output_dir = output_dir or os.path.join(cfg["UPLOAD_FOLDER"], "bills")
    os.makedirs(output_dir, exist_ok=True)
    file_path = os.path.join(output_dir, f"{bill.bill_number}.pdf")

    brand = bill.flat.society.branding(cfg)

    styles = getSampleStyleSheet()
    base_style = ParagraphStyle("BaseUnicode", parent=styles["Normal"], fontName=FONT_REGULAR)
    title_style = ParagraphStyle("TitleXL", parent=base_style, fontName=FONT_BOLD, fontSize=16, spaceAfter=2)
    small = ParagraphStyle("Small", parent=base_style, fontSize=8, textColor=colors.grey)

    doc = SimpleDocTemplate(file_path, pagesize=A4,
                             leftMargin=18 * mm, rightMargin=18 * mm,
                             topMargin=14 * mm, bottomMargin=14 * mm)
    story = []

    # --- Header: logo + society info ---
    logo_path = brand["logo_path"]
    logo_flowable = Image(logo_path, width=20 * mm, height=20 * mm) if os.path.exists(logo_path) else Paragraph("", base_style)

    society_info = Paragraph(
        f"<b>{brand['name']}</b><br/>{brand['address'] or ''}<br/>"
        f"Reg. No: {brand['reg_no'] or 'N/A'}", base_style
    )
    header_table = Table([[logo_flowable, society_info]], colWidths=[24 * mm, 140 * mm])
    header_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    story.append(header_table)
    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph("MAINTENANCE BILL", title_style))
    story.append(Paragraph(f"Bye-law 66-71 compliant | Bill No: <b>{bill.bill_number}</b>", small))
    story.append(Spacer(1, 4 * mm))

    # --- Bill-to / period info ---
    flat = bill.flat
    info_data = [
        ["Flat / Shop No.", flat.display_name, "Bill Period",
         f"{bill.period_start.strftime('%d-%b-%Y')} to {bill.period_end.strftime('%d-%b-%Y')}"],
        ["Owner", flat.owner.name if flat.owner else "N/A", "Due Date", bill.due_date.strftime('%d-%b-%Y')],
        ["Unit Type", flat.unit_type.value.title(), "Area (sqft)", str(flat.carpet_area_sqft)],
    ]
    info_table = Table(info_data, colWidths=[35 * mm, 55 * mm, 30 * mm, 44 * mm])
    info_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), FONT_REGULAR),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("FONTNAME", (0, 0), (0, -1), FONT_BOLD),
        ("FONTNAME", (2, 0), (2, -1), FONT_BOLD),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.lightgrey),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 6 * mm))

    # --- Charges table ---
    rows = [["Description", "Amount (₹)"]]
    rows.append(["Base Maintenance Charges", f"{float(bill.base_amount):,.2f}"])
    for name, amount in (bill.breakage_breakdown_json or {}).items():
        rows.append([name, f"{float(amount):,.2f}"])
    if float(bill.arrears_amount or 0) > 0:
        rows.append(["Arrears (Previous Dues)", f"{float(bill.arrears_amount):,.2f}"])
    if float(bill.late_fee_amount or 0) > 0:
        rows.append([f"Late Fee (after {bill.due_date.strftime('%d-%b')})", f"{float(bill.late_fee_amount):,.2f}"])
    rows.append(["TOTAL PAYABLE", f"{float(bill.total_amount):,.2f}"])

    charges_table = Table(rows, colWidths=[120 * mm, 44 * mm])
    style = [
        ("FONTNAME", (0, 0), (-1, -1), FONT_REGULAR),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a5f")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.lightgrey),
        ("FONTNAME", (0, -1), (-1, -1), FONT_BOLD),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e8eef5")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    charges_table.setStyle(TableStyle(style))
    story.append(charges_table)
    story.append(Spacer(1, 8 * mm))

    # --- QR + payment instructions ---
    qr_img = _upi_qr_image(brand["upi_vpa"], brand["name"], float(bill.total_amount),
                            f"{bill.bill_number}")
    pay_text = Paragraph(
        f"<b>Scan &amp; Pay via UPI</b><br/>VPA: {brand['upi_vpa']}<br/>"
        f"Amount: ₹{float(bill.total_amount):,.2f}<br/>"
        "<font size=8 color='grey'>Please mention the Bill No. as payment remark.</font>",
        base_style
    )
    pay_table = Table([[qr_img, pay_text]], colWidths=[36 * mm, 128 * mm])
    pay_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    story.append(pay_table)
    story.append(Spacer(1, 10 * mm))
    story.append(Paragraph(
        "This is a system-generated bill under the Society's Bye-laws 66-71 "
        "(Maharashtra Co-operative Societies Act, 1960 / Model Bye-laws 2014). "
        "For queries contact the Managing Committee.", small
    ))

    doc.build(story)
    return file_path
