"""Integrated identity verification routes.

Required sequence: ID Upload -> ID Scanning -> Face Registration ->
Face Matching -> Personal Information -> Final Verification.
"""
import json
import os
import re
from datetime import datetime

from flask import (
    Blueprint, render_template, redirect, url_for, flash, request,
    current_app, jsonify, send_from_directory, abort,
)
from flask_login import login_required, current_user

from extensions import db
from models.user import User
from models.verification import VerificationAttempt
from models.notification import Notification
from routes.services import verification as verifier

verify_bp = Blueprint("verify", __name__, url_prefix="/verify")

UPLOAD_SUBFOLDER = "verify"

SUPPORTED_ID_TYPES = [
    "PhilID / National ID",
    "Driver's License",
    "Passport",
    "SSS ID",
    "PhilHealth ID",
    "TIN ID",
    "Voter's ID",
    "Company ID",
]


def verify_folder():
    folder = os.path.join(current_app.static_folder, UPLOAD_SUBFOLDER)
    os.makedirs(folder, exist_ok=True)
    return folder


def get_attempt_or_404(attempt_id):
    attempt = db.session.get(VerificationAttempt, attempt_id)
    if attempt is None or attempt.user_id != current_user.id:
        abort(404)
    return attempt


def save_image(image_bytes, filename):
    with open(os.path.join(verify_folder(), filename), "wb") as handle:
        handle.write(image_bytes)
    return filename


# ==========================================
# MAIN PAGE (multi-step wizard)
# ==========================================

@verify_bp.route("/", methods=["GET"])
@login_required
def start():
    """Show the verification wizard, resuming an unfinished attempt."""
    attempt = VerificationAttempt.query.filter_by(
        user_id=current_user.id, result="pending"
    ).order_by(VerificationAttempt.created_at.desc()).first()

    return render_template(
        "verify/verify.html",
        attempt=attempt,
        attempt_data=attempt.to_dict() if attempt else None,
        id_types=SUPPORTED_ID_TYPES,
        ocr_ready=verifier.ocr_available(),
    )


@verify_bp.route("/cancel", methods=["POST"])
@login_required
def cancel():
    """Abandon the current attempt and start fresh."""
    attempt = VerificationAttempt.query.filter_by(
        user_id=current_user.id, result="pending"
    ).order_by(VerificationAttempt.created_at.desc()).first()
    if attempt:
        db.session.delete(attempt)
        db.session.commit()
        flash("Verification cancelled. You can start again anytime.", "info")
    return redirect(url_for("verify.start"))


# ==========================================
# STEP 1: ID UPLOAD + OCR SCANNING
# ==========================================

@verify_bp.route("/upload-id", methods=["POST"])
@login_required
def upload_id():
    """Receive the ID image, run OCR, and report what was read."""
    id_type = request.form.get("id_type", "").strip()
    document = request.files.get("id_document")

    # Read the bytes immediately (Werkzeug stream position can shift)
    image_bytes = document.read() if document else b""

    filename = document.filename if document else ""
    extension = ""
    if filename and "." in filename:
        extension = filename.rsplit(".", 1)[-1].lower()

    if id_type not in SUPPORTED_ID_TYPES:
        return jsonify(error="Please select a supported ID type."), 400
    if not filename:
        return jsonify(error="Please upload a photo of your valid ID."), 400
    if extension not in {"png", "jpg", "jpeg", "webp"}:
        return jsonify(error="ID image must be PNG, JPG, JPEG, or WEBP."), 400

    if len(image_bytes) < 5000:
        return jsonify(error="That image looks empty. Please upload a clear photo of your ID."), 400

    # OCR scan
    if not verifier.ocr_available():
        return jsonify(error="ID scanning is not available on this server. Please contact the administrator."), 500

    text, quality = verifier.scan_id_text(image_bytes)
    fields = verifier.extract_id_fields(text) if text else {}

    found = sum(1 for key in ("full_name", "date_of_birth", "id_number") if fields.get(key))

    # A good scan must at least read a name and an ID number
    if quality == "failed" or found < 2:
        return jsonify(
            error=(
                "The ID could not be read clearly. "
                "Please retake the photo with good lighting, make sure the "
                "whole ID is visible and flat, then submit it again."
            ),
            retry=True,
        ), 422

    # Success: create the attempt and store everything
    attempt = VerificationAttempt(
        user_id=current_user.id,
        id_document=f"user_{current_user.id}_id.{extension}",
        id_document_type=id_type,
        id_scanned=True,
        extracted_full_name=fields.get("full_name"),
        extracted_date_of_birth=fields.get("date_of_birth"),
        extracted_address=fields.get("address"),
        extracted_id_number=fields.get("id_number"),
        extracted_expiration=fields.get("expiration"),
        scan_message="ID scanned successfully.",
    )

    existing = VerificationAttempt.query.filter_by(user_id=current_user.id, result="pending").all()
    for old in existing:
        db.session.delete(old)

    db.session.add(attempt)
    try:
        save_image(image_bytes, attempt.id_document)
        db.session.commit()
    except Exception:
        db.session.rollback()
        return jsonify(error="Unable to save the ID. Please try again."), 500

    return jsonify(
        attempt=attempt.to_dict(),
        message=(
            "ID scanned successfully! "
            f"Read the name{'' if fields.get('full_name') else ' (not detected)'}"
            f", date of birth{'' if fields.get('date_of_birth') else ' (not detected)'}"
            f", and ID number{'' if fields.get('id_number') else ' (not detected)'} "
            "from your ID. You can now proceed to face capture."
        ),
    )


# ==========================================
# STEP 2: FACE CAPTURE + MATCHING VS ID PHOTO
# ==========================================

@verify_bp.route("/capture-face", methods=["POST"])
@login_required
def capture_face():
    """Capture the live face and compare it with the face photo on the ID."""
    attempt = VerificationAttempt.query.filter_by(
        user_id=current_user.id, result="pending"
    ).order_by(VerificationAttempt.created_at.desc()).first()

    if not attempt or not attempt.id_scanned:
        return jsonify(error="Please scan your ID first."), 400

    image_b64 = request.form.get("image", "")
    if not image_b64 or "," not in image_b64:
        return jsonify(error="No face captured. Please try again."), 400

    import base64
    try:
        image_bytes = base64.b64decode(image_b64.split(",", 1)[1])
    except Exception:
        return jsonify(error="Invalid image data. Please try again."), 400

    face_encoding = verifier.extract_face_encoding(image_bytes)
    if face_encoding is None:
        return jsonify(
            error=(
                "No clear face was detected. Follow the on-screen tips: look "
                "straight at the camera, ensure good lighting, keep your whole "
                "face visible, then try again."
            ),
            retry=True,
        ), 422

    id_encoding = verifier.extract_face_encoding(_read_id_bytes(attempt.id_document))
    if id_encoding is None:
        return jsonify(
            error=(
                "No face was found on the uploaded ID. Make sure the ID photo "
                "is visible and not blurred, then upload the ID again."
            ),
            retry_id=True,
        ), 422

    score = verifier.compare_faces(face_encoding, id_encoding)
    matched = score >= verifier.MATCH_THRESHOLD

    attempt.face_photo = f"user_{current_user.id}_face.jpg"
    attempt.face_score = round(score, 4)
    attempt.face_matched = matched

    try:
        save_image(image_bytes, attempt.face_photo)
        db.session.commit()
    except Exception:
        db.session.rollback()
        return jsonify(error="Unable to save the capture. Please try again."), 500

    if not matched:
        return jsonify(
            attempt=attempt.to_dict(),
            matched=False,
            score=round(score, 4),
            message=(
                f"Your face does not match the photo on the ID "
                f"(similarity {round(score * 100)}%). Please retake the capture "
                "with better lighting and look straight at the camera."
            ),
        )

    return jsonify(
        attempt=attempt.to_dict(),
        matched=True,
        score=round(score, 4),
        message=f"Face matched the ID photo (similarity {round(score * 100)}%)!",
    )


def _read_id_bytes(filename):
    with open(os.path.join(verify_folder(), filename), "rb") as handle:
        return handle.read()


# ==========================================
# STEP 3: PERSONAL INFORMATION REVIEW + SUBMIT
# ==========================================

@verify_bp.route("/submit-info", methods=["POST"])
@login_required
def submit_info():
    """Only reachable after both ID scan and face match succeeded.

    Saves the reviewed personal information and the final result.
    """
    attempt = VerificationAttempt.query.filter_by(
        user_id=current_user.id, result="pending"
    ).order_by(VerificationAttempt.created_at.desc()).first()

    if not attempt or not attempt.id_scanned:
        flash("Please complete the ID scan first.", "warning")
        return redirect(url_for("verify.start"))

    if not attempt.face_matched:
        flash("Face matching has not been completed successfully.", "warning")
        return redirect(url_for("verify.start"))

    # The user may correct minor OCR mistakes before final submission
    attempt.extracted_full_name = request.form.get("full_name", "").strip() or attempt.extracted_full_name
    attempt.extracted_date_of_birth = request.form.get("date_of_birth", "").strip() or attempt.extracted_date_of_birth
    attempt.extracted_address = request.form.get("address", "").strip() or attempt.extracted_address
    attempt.extracted_id_number = request.form.get("id_number", "").strip() or attempt.extracted_id_number

    if not all([attempt.extracted_full_name, attempt.extracted_id_number]):
        flash("Full name and ID number are required to finish verification.", "danger")
        return redirect(url_for("verify.start"))

    # Calculate age if a DOB is available
    age = _age_fromdob(attempt.extracted_date_of_birth)

    attempt.result = "passed"
    attempt.completed_at = datetime.now()
    db.session.commit()

    # Mirror the verified info onto the user account
    current_user.id_document = attempt.id_document
    current_user.id_document_type = attempt.id_document_type
    current_user.id_verified = True
    current_user.id_verified_by_id = None          # system-verified via OCR + face
    current_user.identity_verified = True
    current_user.identity_verified_at = attempt.completed_at
    current_user.identity_full_name = attempt.extracted_full_name
    current_user.identity_birth_date = attempt.extracted_date_of_birth
    current_user.identity_address = attempt.extracted_address
    current_user.identity_id_number = attempt.extracted_id_number

    # Also enroll the verified face for Face ID login
    try:
        face_bytes = _read_file(attempt.face_photo)
        face_encoding = verifier.extract_face_encoding(face_bytes)
        if face_encoding:
            current_user.face_encoding = json.dumps(face_encoding)
            current_user.face_photo = attempt.face_photo
            current_user.face_enrolled_at = attempt.completed_at
    except Exception:
        pass   # Face ID enrollment is optional; verification still passes

    try:
        db.session.add(Notification(
            user_id=current_user.id,
            title="Identity Verified",
            message=(
                "Your identity was verified successfully using your "
                f"{attempt.id_document_type} and face matching."
            ),
            notification_type="Account",
            is_read=False,
        ))
        db.session.commit()
    except Exception:
        db.session.rollback()

    flash("Identity verification completed successfully!", "success")
    return redirect(url_for("verify.result", attempt_id=attempt.id))


def _age_fromdob(dob_text):
    """Return the age in years from a DOB string, or None if unparseable."""
    if not dob_text:
        return None
    for fmt in ("%m/%d/%Y", "%d/%m/%Y", "%m-%d-%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            dob = datetime.strptime(re.sub(r"\s+", " ", dob_text.strip()), fmt)
            today = datetime.now()
            return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        except Exception:
            continue
    return None


def _read_file(filename):
    with open(os.path.join(verify_folder(), filename), "rb") as handle:
        return handle.read()


# ==========================================
# STEP 4: FINAL RESULT PAGE
# ==========================================

@verify_bp.route("/result/<int:attempt_id>")
@login_required
def result(attempt_id):
    attempt = get_attempt_or_404(attempt_id)
    age = _age_fromdob(attempt.extracted_date_of_birth)
    return render_template(
        "verify/result.html",
        attempt=attempt,
        age=age,
    )


# ==========================================
# IMAGE SERVING (owner or admin only)
# ==========================================

@verify_bp.route("/attempt/<int:attempt_id>/id-image")
@login_required
def attempt_id_image(attempt_id):
    attempt = db.session.get(VerificationAttempt, attempt_id)
    if attempt is None or (attempt.user_id != current_user.id and current_user.role != "admin"):
        abort(404)
    return send_from_directory(verify_folder(), attempt.id_document)


@verify_bp.route("/attempt/<int:attempt_id>/face-image")
@login_required
def attempt_face_image(attempt_id):
    attempt = db.session.get(VerificationAttempt, attempt_id)
    if attempt is None or (attempt.user_id != current_user.id and current_user.role != "admin"):
        abort(404)
    if not attempt.face_photo:
        abort(404)
    return send_from_directory(verify_folder(), attempt.face_photo)
