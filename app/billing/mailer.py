import os
from flask import current_app
from flask_mail import Message
from app.extensions import mail


def email_bill(bill):
    if not bill.flat.owner or not bill.flat.owner.email:
        return False, "No owner email on file"

    society_name = bill.flat.society.name if bill.flat.society else current_app.config["SOCIETY_NAME"]

    msg = Message(
        subject=f"Maintenance Bill {bill.bill_number} — {society_name}",
        recipients=[bill.flat.owner.email],
        body=(
            f"Dear {bill.flat.owner.name},\n\n"
            f"Please find attached your maintenance bill for {bill.flat.display_name} "
            f"for the period {bill.period_start} to {bill.period_end}.\n\n"
            f"Total Payable: Rs. {float(bill.total_amount):,.2f}\n"
            f"Due Date: {bill.due_date}\n\n"
            "You can pay instantly using the UPI QR code on the attached bill.\n\n"
            f"Regards,\n{society_name} Managing Committee"
        ),
    )
    if bill.pdf_path and os.path.exists(bill.pdf_path):
        with open(bill.pdf_path, "rb") as f:
            msg.attach(f"{bill.bill_number}.pdf", "application/pdf", f.read())

    try:
        mail.send(msg)
        return True, "sent"
    except Exception as exc:  # pragma: no cover - network dependent
        return False, str(exc)


def email_document(to_email, subject, body_text, pdf_path=None, attachment_name="document.pdf"):
    msg = Message(subject=subject, recipients=[to_email], body=body_text)
    if pdf_path and os.path.exists(pdf_path):
        with open(pdf_path, "rb") as f:
            msg.attach(attachment_name, "application/pdf", f.read())
    try:
        mail.send(msg)
        return True, "sent"
    except Exception as exc:  # pragma: no cover
        return False, str(exc)
