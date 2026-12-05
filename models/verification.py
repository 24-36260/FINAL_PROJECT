"""VerificationAttempt model: one integrated identity verification record."""
from extensions import db


class VerificationAttempt(db.Model):
    __tablename__ = "verification_attempts"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    user = db.relationship("User", backref="verification_attempts")

    # Step 1: ID upload + scan
    id_document = db.Column(db.String(255), nullable=False)   # saved file name
    id_document_type = db.Column(db.String(50), nullable=False)
    id_scanned = db.Column(db.Boolean, default=False, nullable=False)
    extracted_full_name = db.Column(db.String(200), nullable=True)
    extracted_date_of_birth = db.Column(db.String(50), nullable=True)
    extracted_address = db.Column(db.Text, nullable=True)
    extracted_id_number = db.Column(db.String(100), nullable=True)
    extracted_expiration = db.Column(db.String(50), nullable=True)
    scan_message = db.Column(db.String(255), nullable=True)

    # Step 2: face capture + matching
    face_photo = db.Column(db.String(255), nullable=True)     # saved file name
    face_score = db.Column(db.Float, nullable=True)           # similarity 0..1
    face_matched = db.Column(db.Boolean, default=False, nullable=False)

    # Step 3: final result
    result = db.Column(db.String(20), default="pending", nullable=False)  # pending | passed | failed
    created_at = db.Column(db.DateTime, default=db.func.now())
    completed_at = db.Column(db.DateTime, nullable=True)

    def to_dict(self):
        """Everything the multi-step page needs to render its current state."""
        return {
            "id": self.id,
            "id_document_type": self.id_document_type,
            "id_image": f"/biometrics/verify/attempt/{self.id}/id-image" if self.id_document else None,
            "face_image": f"/biometrics/verify/attempt/{self.id}/face-image" if self.face_photo else None,
            "id_scanned": self.id_scanned,
            "scan_message": self.scan_message,
            "full_name": self.extracted_full_name,
            "date_of_birth": self.extracted_date_of_birth,
            "address": self.extracted_address,
            "id_number": self.extracted_id_number,
            "expiration": self.extracted_expiration,
            "face_matched": self.face_matched,
            "face_score": self.face_score,
            "result": self.result,
        }
