import uuid
import os
from datetime import date
from werkzeug.utils import secure_filename

from flask import (
    Blueprint, render_template, request, jsonify, send_file, redirect,
    url_for, flash, abort, current_app
)
from flask_login import login_required, current_user

from app.extensions import db
from app.models import ChatLog, GeneratedDocument, Flat, Bill, BillStatusEnum
from app.chatbot.rag import answer_question
from app.chatbot.ingest import build_index
from app.chatbot.doc_gen import generate_agm_notice, generate_noc, generate_defaulter_letter
from app.utils import committee_required

chatbot_bp = Blueprint("chatbot", __name__, url_prefix="/chatbot")


def _get_flat_or_404(flat_id):
    """Fetch a flat scoped to the current user's society — prevents
    generating a NOC/defaulter letter for another society's flat."""
    return Flat.query.filter_by(id=flat_id, society_id=current_user.society_id).first_or_404()


@chatbot_bp.route("/")
@login_required
def chat_ui():
    history = (ChatLog.query.filter_by(user_id=current_user.id)
               .order_by(ChatLog.created_at.desc()).limit(20).all())
    return render_template("chatbot/chat.html", history=history)


@chatbot_bp.route("/ask", methods=["POST"])
@login_required
def ask():
    payload = request.get_json(force=True) if request.is_json else request.form
    question = (payload.get("question") or "").strip()
    language = payload.get("language", "en")
    if not question:
        return jsonify({"error": "Question is required."}), 400

    try:
        answer, sources = answer_question(question, language)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 503
    except Exception as e:  # pragma: no cover
        return jsonify({"error": f"AI service error: {e}"}), 502

    log = ChatLog(user_id=current_user.id, question=question, answer=answer,
                   language=language, sources_json=sources)
    db.session.add(log)
    db.session.commit()

    return jsonify({"answer": answer, "sources": sources, "log_id": log.id})


@chatbot_bp.route("/clear", methods=["POST"])
@login_required
def clear_history():
    ChatLog.query.filter_by(user_id=current_user.id).delete()
    db.session.commit()
    return jsonify({"status": "success"})


ATTACHMENT_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ATTACHMENT_MIMETYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif",
}


@chatbot_bp.route("/ask-with-file", methods=["POST"])
@login_required
def ask_with_file():
    """
    Ask a question about a document or image attached to THIS message only —
    distinct from /upload, which permanently adds a PDF to the shared
    Bye-laws knowledge base. Nothing here touches that index; the file is
    used only to answer this one question. Available to any logged-in user
    (not restricted to committee/admin, since it doesn't affect shared data).
    """
    question = (request.form.get("question") or "").strip()
    language = request.form.get("language", "en")
    file = request.files.get("file")

    if not question:
        return jsonify({"error": "Question is required."}), 400
    if not file or file.filename == "":
        return jsonify({"error": "No file attached."}), 400

    filename = secure_filename(file.filename)
    ext = os.path.splitext(filename)[1].lower()

    try:
        if ext in ATTACHMENT_IMAGE_EXTS:
            from app.chatbot.rag import answer_about_image
            image_bytes = file.read()
            answer = answer_about_image(question, image_bytes, ATTACHMENT_MIMETYPES[ext], language)
            sources = [{"attached_file": filename, "type": "image"}]
        elif ext == ".pdf":
            from app.chatbot.rag import extract_pdf_text, answer_about_document
            document_text = extract_pdf_text(file.stream)
            answer = answer_about_document(question, document_text, filename, language)
            sources = [{"attached_file": filename, "type": "document"}]
        else:
            return jsonify({"error": "Only PDF documents or images (PNG/JPG/WEBP/GIF) are supported."}), 400
    except Exception as e:  # pragma: no cover
        return jsonify({"error": f"AI service error: {e}"}), 502

    log = ChatLog(user_id=current_user.id, question=f"[📎 {filename}] {question}",
                   answer=answer, language=language, sources_json=sources)
    db.session.add(log)
    db.session.commit()

    return jsonify({"answer": answer, "sources": sources, "log_id": log.id, "filename": filename})


@chatbot_bp.route("/upload", methods=["POST"])
@login_required
@committee_required
def upload_document():
    """Lets a committee/admin member add another PDF (e.g. a bye-law
    amendment) to the shared knowledge base and rebuilds the index
    immediately. Restricted to committee+ — not every member, since it
    rewrites the knowledge base every other society's chatbot also reads
    from (see the NOTE on the `build-byelaw-index` CLI command)."""
    if "file" not in request.files:
        return jsonify({"error": "No file part provided."}), 400

    file = request.files["file"]
    if file.filename == "":
        return jsonify({"error": "No selected file."}), 400

    if not file.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Only PDF files related to society bye-laws are accepted."}), 400

    filename = secure_filename(file.filename)
    upload_dir = current_app.config["BYELAWS_DIR"]
    os.makedirs(upload_dir, exist_ok=True)
    file.save(os.path.join(upload_dir, filename))

    try:
        chunk_count = build_index()
        return jsonify({
            "status": "success",
            "message": f"Uploaded and indexed '{filename}' ({chunk_count} chunks across all documents).",
        })
    except Exception as e:
        return jsonify({"error": f"Failed to process PDF: {str(e)}"}), 500


# ---------------------------------------------------------------------------
# Document generators (AGM Notice / NOC / Defaulter Letter)
# ---------------------------------------------------------------------------
@chatbot_bp.route("/documents")
@login_required
@committee_required
def documents_home():
    sid = current_user.society_id
    flats = Flat.query.filter_by(society_id=sid).order_by(Flat.wing, Flat.flat_no).all()
    docs = (GeneratedDocument.query.filter_by(society_id=sid)
            .order_by(GeneratedDocument.created_at.desc()).limit(30).all())
    return render_template("chatbot/documents.html", flats=flats, docs=docs)


@chatbot_bp.route("/documents/agm-notice", methods=["POST"])
@login_required
@committee_required
def create_agm_notice():
    notice_no = f"AGM-{date.today().strftime('%Y%m%d')}-{uuid.uuid4().hex[:4].upper()}"
    agenda = [line.strip() for line in request.form.get("agenda", "").split("\n") if line.strip()]
    path = generate_agm_notice(
        meeting_date=request.form["meeting_date"],
        meeting_time=request.form["meeting_time"],
        venue=request.form["venue"],
        agenda_items=agenda,
        notice_no=notice_no,
        society=current_user.society,
    )
    doc = GeneratedDocument(society_id=current_user.society_id, doc_type="agm_notice",
                             title=f"AGM Notice {notice_no}",
                             generated_by_id=current_user.id, pdf_path=path,
                             meta_json={"agenda": agenda})
    db.session.add(doc)
    db.session.commit()
    flash("AGM Notice generated.", "success")
    return redirect(url_for("chatbot.documents_home"))


@chatbot_bp.route("/documents/noc", methods=["POST"])
@login_required
@committee_required
def create_noc():
    flat = _get_flat_or_404(int(request.form["flat_id"]))
    noc_no = f"NOC-{date.today().strftime('%Y%m%d')}-{uuid.uuid4().hex[:4].upper()}"
    path = generate_noc(
        flat_display=flat.display_name,
        owner_name=flat.owner.name if flat.owner else request.form.get("owner_name", ""),
        purpose=request.form["purpose"],
        noc_no=noc_no,
        society=current_user.society,
    )
    doc = GeneratedDocument(society_id=current_user.society_id, doc_type="noc",
                             title=f"NOC {noc_no}", flat_id=flat.id,
                             generated_by_id=current_user.id, pdf_path=path)
    db.session.add(doc)
    db.session.commit()
    flash("NOC generated.", "success")
    return redirect(url_for("chatbot.documents_home"))


@chatbot_bp.route("/documents/defaulter-letter", methods=["POST"])
@login_required
@committee_required
def create_defaulter_letter():
    flat = _get_flat_or_404(int(request.form["flat_id"]))
    unpaid_bills = Bill.query.filter(
        Bill.flat_id == flat.id,
        Bill.status.in_([BillStatusEnum.UNPAID, BillStatusEnum.PARTIAL, BillStatusEnum.OVERDUE]),
    ).all()
    balance = sum(b.balance_due for b in unpaid_bills)
    letter_no = f"DEF-{date.today().strftime('%Y%m%d')}-{uuid.uuid4().hex[:4].upper()}"
    path = generate_defaulter_letter(
        flat_display=flat.display_name,
        owner_name=flat.owner.name if flat.owner else "Owner",
        balance_due=balance,
        bill_numbers=[b.bill_number for b in unpaid_bills] or ["N/A"],
        letter_no=letter_no,
        society=current_user.society,
    )
    doc = GeneratedDocument(society_id=current_user.society_id, doc_type="defaulter_letter",
                             title=f"Defaulter Letter {letter_no}",
                             flat_id=flat.id, generated_by_id=current_user.id, pdf_path=path)
    db.session.add(doc)
    db.session.commit()
    flash("Defaulter letter generated.", "success")
    return redirect(url_for("chatbot.documents_home"))


@chatbot_bp.route("/documents/<int:doc_id>/pdf")
@login_required
@committee_required
def download_document(doc_id):
    doc = GeneratedDocument.query.filter_by(id=doc_id, society_id=current_user.society_id).first_or_404()
    return send_file(doc.pdf_path, as_attachment=True)
