"""Integrated identity verification service: OCR ID scanning + face matching.

Uses open-source tools only:
- Tesseract OCR (pytesseract) for reading text from the uploaded ID image
- OpenCV + YuNet for face detection, and a HOG-style face encoding for matching
"""
import os
import re
import cv2
import numpy as np

from flask import current_app

try:
    import pytesseract
except ImportError:            # pytesseract not installed
    pytesseract = None

# Locate the bundled Tesseract (installed under tools/tesseract in the project)
_TESSERACT_RELATIVE = os.path.join("tools", "tesseract", "tesseract.exe")

FACE_MODEL = "face_detection_yunet_2023mar.onnx"
MATCH_THRESHOLD = 0.72        # minimum cosine similarity to accept a face match

# ID number patterns per supported ID type (used to locate the ID number in OCR text)
ID_NUMBER_PATTERNS = {
    "PhilID / National ID": r"(?:\d{4}\s*[-\s]?\d{4}\s*[-\s]?\d{4})",
    "Driver's License": r"(?i)(?:no\.?\s*)([A-Z]\d{2}[-\s]?\d{2}[-\s]?\d{6})",
    "Passport": r"(?i)(?:passport\s*no\.?|p[^^\n]{0,5}no\.?)\s*[:\s]*([A-Z0-9]{7,9})",
    "SSS ID": r"(?i)(?:sss\s*)?(\d{2}[-\s]?\d{7}[-\s]?\d)",
    "PhilHealth ID": r"(?i)(?:philhealth\s*)?(\d{2}[-\s]?\d{9}[-\s]?\d)",
    "TIN ID": r"(?i)(?:tin\s*)?(\d{3}[-\s]?\d{3}[-\s]?\d{3})",
    "Voter's ID": r"(?i)(?:voter|precinct)[^^\n]{0,40}?(\d{4,12})",
    "Company ID": r"(?i)(?:employee|id)\s*no\.?\s*[:\s]*([A-Z0-9-]{3,20})",
}

# Common birthday line patterns on Philippine IDs
DOB_PATTERNS = [
    r"(?i)(?:date\s*of\s*birth|birth\s*date|b\.?date|dob)\s*[:\-]?\s*([0-9]{1,2}[/\-.][0-9]{1,2}[/\-.][0-9]{2,4})",
    r"(?i)(?:date\s*of\s*birth|birth\s*date|b\.?date|dob)\s*[:\-]?\s*([0-9]{1,2}\s+[A-Za-z]{3,9}\s+[0-9]{4})",
    r"(?i)\b([0-9]{1,2}[/\-.][0-9]{1,2}[/\-.][0-9]{4})\b",
]


def _tesseract_path():
    """Path of the bundled tesseract.exe if it exists."""
    # Walk up from the package dir to the project root (which holds tools/)
    package_dir = current_app.root_path
    project_root = os.path.dirname(package_dir)
    candidates = [
        os.path.join(package_dir, _TESSERACT_RELATIVE),
        os.path.join(project_root, _TESSERACT_RELATIVE),
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def ocr_available():
    """True when both pytesseract and the Tesseract engine are ready."""
    return pytesseract is not None and _tesseract_path() is not None


def preprocess_id_image(image_bytes):
    """Decode + deskew/light-normalize an ID photo so OCR reads it better."""
    image = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return None, None

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    gray = cv2.fastNlMeansDenoising(gray, None, 10, 7, 21)
    # Adaptive threshold handles uneven lighting on laminated IDs
    binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                   cv2.THRESH_BINARY, 31, 15)
    return image, binary


def scan_id_text(image_bytes):
    """Run OCR over the ID image.

    Returns (text, quality) where quality is 'good' | 'poor' | 'failed'.
    """
    if not ocr_available():
        return None, "failed"

    pytesseract.pytesseract.tesseract_cmd = _tesseract_path()
    # Point Tesseract at its bundled language data
    tessdata = os.path.join(os.path.dirname(_tesseract_path()), "tessdata")
    if os.path.exists(tessdata):
        os.environ["TESSDATA_PREFIX"] = tessdata

    _, binary = preprocess_id_image(image_bytes)
    if binary is None:
        return None, "failed"

    try:
        text = pytesseract.image_to_string(binary, config="--psm 6")
        text_alt = pytesseract.image_to_string(binary, config="--psm 11")
    except Exception:
        return None, "failed"

    combined = (text or "") + "\n" + (text_alt or "")
    letters = len(re.findall(r"[A-Za-z]", combined))
    digits = len(re.findall(r"\d", combined))

    if letters >= 40 and digits >= 4:
        return combined, "good"
    if letters + digits >= 10:
        return combined, "poor"
    return combined, "failed"


def extract_id_fields(text):
    """Pull full name, DOB, ID number, and address out of raw OCR text.

    Returns a dict; values are None when not found/readable.
    """
    fields = {
        "full_name": None,
        "date_of_birth": None,
        "id_number": None,
        "address": None,
        "expiration": None,
    }
    if not text:
        return fields

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    # --- Full name: the line with the most capitalized words near the top ----
    best_name, best_score = None, 0
    for line in lines[:12]:
        # Strip OCR artifacts (stray pipes, brackets, stray punctuation)
        cleaned = re.sub(r"[^A-Za-z'\- ]", " ", line)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        words = cleaned.split()
        if len(words) < 2 or len(words) > 6:
            continue
        caps = sum(1 for w in words if w[:1].isupper())
        # Skip lines that look like labels or contain digits
        if any(ch.isdigit() for ch in line):
            continue
        if re.search(r"(?i)(republic|philippines|birth|date|address|license|passport|republika)", line):
            continue
        score = caps * 10 + len(words)
        if caps >= 2 and score > best_score:
            best_name, best_score = cleaned, score
    fields["full_name"] = best_name

    # --- Date of birth --------------------------------------------------------
    for pattern in DOB_PATTERNS:
        match = re.search(pattern, text)
        if match:
            fields["date_of_birth"] = match.group(1).strip()
            break

    # --- ID number: try the type-specific pattern, then any long digit run ----
    for id_type, pattern in ID_NUMBER_PATTERNS.items():
        match = re.search(pattern, text)
        if match:
            fields["id_number"] = (match.group(1) if match.groups() else match.group(0)).strip()
            break
    if not fields["id_number"]:
        match = re.search(r"\b(\d[\d\s-]{8,})\b", text)
        if match:
            fields["id_number"] = re.sub(r"[^\dA-Za-z-]", "", match.group(1))

    # --- Expiration ------------------------------------------------------------
    match = re.search(r"(?i)(?:expiration|expiry|valid\s*until|expires?)\s*[:\-]?\s*([0-9]{1,2}[/\-.][0-9]{1,2}[/\-.][0-9]{2,4})", text)
    if match:
        fields["expiration"] = match.group(1).strip()

    # --- Address: a line containing typical address keywords ------------------
    for line in lines:
        if re.search(r"(?i)\b(st(?:reet)?|ave(?:nue)?|brgy|barangay|purok|sitio|subdivision|subd|city|province|road|rd)\b", line) and len(line) > 12:
            fields["address"] = line
            break

    return fields


def extract_face_encoding(image_bytes):
    """Detect the largest face and return a normalized HOG-style encoding."""
    image = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return None

    height, width = image.shape[:2]
    if width < 100 or height < 100:
        return None

    try:
        # YuNet is most reliable on smaller frames; downscale huge images.
        scale = 1.0
        if max(width, height) > 800:
            scale = 800 / max(width, height)
            image_small = cv2.resize(image, (int(width * scale), int(height * scale)))
        else:
            image_small = image
        detector = cv2.FaceDetectorYN.create(
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), FACE_MODEL),
            "", (image_small.shape[1], image_small.shape[0]), score_threshold=0.6,
        )
    except Exception:
        return None

    _, faces = detector.detect(image_small)
    if faces is None or len(faces) == 0:
        # Retry at half resolution - YuNet sometimes misses faces at full size
        small = cv2.resize(image, (width // 2 or 1, height // 2 or 1))
        try:
            detector = cv2.FaceDetectorYN.create(
                os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), FACE_MODEL),
                "", (small.shape[1], small.shape[0]), score_threshold=0.6,
            )
            _, faces = detector.detect(small)
        except Exception:
            return None
    if faces is None or len(faces) == 0:
        return None

    face_data = max(faces, key=lambda f: f[14])
    # Coordinates are in the (possibly downscaled) detection image
    det_w, det_h = (image_small.shape[1], image_small.shape[0])
    sx, sy = width / det_w, height / det_h
    x, y, w, h = [int(v * sx) for v in face_data[:2]] + [int(face_data[2] * sx), int(face_data[3] * sy)]

    pad_x, pad_y = int(w * 0.15), int(h * 0.15)
    x1, y1 = max(0, x - pad_x), max(0, y - pad_y)
    x2, y2 = min(width, x + w + pad_x), min(height, y + h + pad_y)
    face = image[y1:y2, x1:x2]
    if face.size == 0:
        return None

    face = cv2.resize(face, (128, 128))
    face = cv2.cvtColor(face, cv2.COLOR_BGR2GRAY)
    face = cv2.equalizeHist(face)

    gx = cv2.Sobel(face, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(face, cv2.CV_32F, 0, 1, ksize=3)
    magnitude = np.sqrt(gx ** 2 + gy ** 2)
    angle = np.arctan2(gy, gx)

    encoding = []
    for by in range(0, 128, 16):
        for bx in range(0, 128, 16):
            block_angle = angle[by:by + 16, bx:bx + 16]
            bins = ((block_angle + np.pi) / (2 * np.pi) * 9).astype(int) % 9
            hist = np.bincount(
                bins.ravel(),
                weights=magnitude[by:by + 16, bx:bx + 16].ravel(),
                minlength=9,
            )
            norm = np.linalg.norm(hist)
            if norm > 0:
                hist = hist / norm
            encoding.extend(hist.tolist())

    encoding = np.asarray(encoding, dtype=np.float32)
    norm = np.linalg.norm(encoding)
    if norm == 0:
        return None
    return (encoding / norm).tolist()


def compare_faces(encoding_a, encoding_b):
    """Cosine similarity between two normalized encodings (1.0 = identical)."""
    a = np.asarray(encoding_a, dtype=np.float32)
    b = np.asarray(encoding_b, dtype=np.float32)
    return float(np.dot(a, b))


def crop_id_photo(image_bytes):
    """Crop the largest face from the ID image (the ID photo) for matching."""
    encoding = extract_face_encoding(image_bytes)
    return encoding
