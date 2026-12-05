# JERGA WORKFLOW Management System

A simple request and approval system for JERGA Builders. Employees submit
requests (leave, overtime, cash advance, etc.) and Admin/HR review them.

## How to run

1. Create and activate a virtual environment (recommended):

```powershell
python -m venv venv
.\venv\Scripts\activate
```

2. Install the dependencies:

```powershell
pip install -r requirements.txt
```

3. Run the app:

```powershell
python app.py
```

Then open http://127.0.0.1:5000 in your browser.

## Creating an admin account

```powershell
flask --app app create-admin
```

Follow the prompts (username, email, password).

## Optional: ID verification (OCR + face matching)

The ID verification feature needs two things that are NOT installed by pip:

1. **Tesseract OCR** — install the Windows build of Tesseract and put the
   whole folder in `tools/tesseract/` next to the app folder, so the file
   `tools/tesseract/tesseract.exe` exists.
2. **YuNet face model** — the file `face_detection_yunet_2023mar.onnx`
   is already included in the repo, next to `app.py`.

Without Tesseract the app still runs fine — only the ID text-scanning
feature is disabled (the face-matching part still works).

## Notes

- The SQLite database (`workflow.db`) is created automatically the first
  time the app starts — no need to set anything up.
## Deploying online (Render)

The repo includes `render.yaml`, so you can deploy with one click:

1. Push this repo to GitHub (already done).
2. Go to https://dashboard.render.com → **New → Blueprint**, and pick this
   repository.
3. Render reads `render.yaml`, installs the requirements and starts the app
   with gunicorn — no other configuration needed.
4. (Optional) add a `SECRET_KEY` environment variable in the Render
   dashboard for production security.

Note: on Render's free tier the SQLite database resets when the service
redeploys. For persistent data attach a Render Disk, or upgrade the plan.

## Main features

- Login / Register (plus optional Face ID login)
- Submit, edit, and track requests
- Admin/HR approve or reject requests
- In-app notifications
- Employee records management (Admin/HR)
- Password reset with an admin-issued 6-digit code
