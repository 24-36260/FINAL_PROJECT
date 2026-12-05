"""Authentication routes: register, login, logout, dashboard, password reset."""
from datetime import datetime, timedelta

from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_user, logout_user, login_required, current_user

from extensions import db
from models.user import User

auth_bp = Blueprint("auth", __name__)

# Email must end in a valid .com domain, e.g. name@gmail.com
EMAIL_SUFFIX = ".com"


def is_valid_com_email(email):
    """Basic shape check + require the address to end in '.com'."""
    import re
    if not email or not email.lower().endswith(EMAIL_SUFFIX):
        return False
    # something@domain.com  (local part, @, domain, then .com)
    return re.match(r"^[^@\s]+@[^@\s]+\.com$", email.lower()) is not None


@auth_bp.route("/")
def index():
    """Send logged-in users to the dashboard, everyone else to login."""
    if current_user.is_authenticated:
        return redirect(url_for("auth.dashboard"))
    return redirect(url_for("auth.login"))


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("auth.dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        # Validate the form
        if not username or not email or not password:
            flash("Please complete all required fields.", "danger")
        elif len(password) < 8:
            flash("Password must contain at least 8 characters.", "danger")
        elif password != confirm_password:
            flash("Passwords do not match.", "danger")
        elif not is_valid_com_email(email):
            flash("Please enter a valid email address ending in .com (e.g. name@gmail.com).", "danger")
        elif User.query.filter((User.username == username) | (User.email == email)).first():
            flash("Username or email is already registered.", "danger")
        else:
            # Create the new account
            new_user = User(username=username, email=email, role="employee")
            new_user.set_password(password)
            try:
                db.session.add(new_user)
                db.session.commit()
                flash("Registration successful! You can now log in.", "success")
                return redirect(url_for("auth.login"))
            except Exception:
                db.session.rollback()
                flash("Registration failed. Please try again.", "danger")

    return render_template("auth/register.html")


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("auth.dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        user = User.query.filter_by(username=username).first()

        if user and user.is_active and user.check_password(password):
            login_user(user)
            flash("Welcome back!", "success")

            # Honor ?next= only for safe, local paths
            next_page = request.args.get("next")
            if next_page and next_page.startswith("/") and not next_page.startswith("//"):
                return redirect(next_page)
            return redirect(url_for("auth.dashboard"))

        flash("Invalid username or password.", "danger")

    return render_template("auth/login.html")


@auth_bp.route("/logout")
@login_required
def logout():
    logout_user()
    flash("You have successfully logged out.", "success")
    return redirect(url_for("auth.login"))


@auth_bp.route("/dashboard")
@login_required
def dashboard():
    """Dashboard with live statistics, chart data, recent requests, and
    notifications — all pulled from the existing database."""
    from sqlalchemy import func, case
    from models.request import EmployeeRequest
    from models.notification import Notification

    from models.employee import Employee

    # Scope: employees see their own requests; admin/HR see everything.
    # Requests the employee cancelled or deleted are hidden from Admin/HR.
    base_query = EmployeeRequest.query
    if current_user.role not in ("admin", "hr"):
        base_query = base_query.filter_by(submitted_by_id=current_user.id)
    else:
        from routes.requests import EMPLOYEE_REMOVED_STATUSES
        base_query = base_query.filter(EmployeeRequest.status.notin_(EMPLOYEE_REMOVED_STATUSES))

    # --- Summary cards -------------------------------------------------
    stats = {
        "total": base_query.count(),
        "pending": base_query.filter_by(status="Pending").count(),
        "approved": base_query.filter_by(status="Approved").count(),
        "rejected": base_query.filter_by(status="Rejected").count(),
    }

    # --- Chart: requests submitted per month ----------------------------
    month = func.strftime("%Y-%m", EmployeeRequest.submitted_at)
    rows = base_query.with_entities(month, func.count(EmployeeRequest.id))\
        .group_by(month).order_by(month).all()
    monthly_map = {m: count for m, count in rows}

    def month_label(d):
        return d.strftime("%b")  # Jan, Feb, ...

    today = datetime.now()
    chart_labels, chart_data = [], []
    for offset in range(11, -1, -1):  # last 12 months, oldest first
        d = today
        for _ in range(offset):
            d = (d.replace(day=1) - timedelta(days=1)).replace(day=1)
        key = d.strftime("%Y-%m")
        chart_labels.append(month_label(d))
        chart_data.append(monthly_map.get(key, 0))

    chart_6_labels, chart_6_data = chart_labels[6:], chart_data[6:]

    # --- Recent requests (latest first, max 6) ---------------------------
    recent_requests = base_query.order_by(EmployeeRequest.submitted_at.desc()).limit(6).all()

    # --- Requests by category (for the category breakdown bars) ----------
    category_rows = base_query.with_entities(
        EmployeeRequest.request_type, func.count(EmployeeRequest.id)
    ).group_by(EmployeeRequest.request_type).all()
    category_counts = [[t, c] for t, c in category_rows]

    # --- Role-specific data ----------------------------------------------
    is_admin = current_user.role in ("admin", "hr")

    pending_approvals = []
    employee_count = 0
    monthly_report = []
    if is_admin:
        # Requests waiting for review (oldest first so nothing is missed)
        pending_approvals = EmployeeRequest.query.filter_by(status="Pending")\
            .order_by(EmployeeRequest.submitted_at.asc()).all()

        employee_count = Employee.query.count()

        # Simple monthly report: how many were submitted vs approved/rejected
        report_month = func.strftime("%Y-%m", EmployeeRequest.submitted_at)
        for key, total, approved, rejected in base_query.with_entities(
            report_month,
            func.count(EmployeeRequest.id),
            func.sum(db.case((EmployeeRequest.status == "Approved", 1), else_=0)),
            func.sum(db.case((EmployeeRequest.status == "Rejected", 1), else_=0)),
        ).group_by(report_month).order_by(report_month.desc()).limit(6).all():
            monthly_report.append({
                "month": datetime.strptime(key, "%Y-%m").strftime("%B %Y"),
                "total": total,
                "approved": approved or 0,
                "rejected": rejected or 0,
            })

    # --- Recent notifications (max 5) ------------------------------------
    recent_notifications = Notification.query.filter_by(user_id=current_user.id)\
        .order_by(Notification.created_at.desc()).limit(5).all()

    # --- Admin: users waiting for a password reset code --------------------
    pending_reset_users = []
    if current_user.role == "admin":
        pending_reset_users = User.query.filter(User.reset_code.isnot(None))\
            .order_by(User.reset_code_expires.desc()).all()

    return render_template(
        "dashboard.html",
        user=current_user,
        stats=stats,
        is_admin=is_admin,
        chart_labels=chart_labels,
        chart_data=chart_data,
        chart_6_labels=chart_6_labels,
        chart_6_data=chart_6_data,
        category_counts=category_counts,
        recent_requests=recent_requests,
        recent_notifications=recent_notifications,
        pending_approvals=pending_approvals,
        employee_count=employee_count,
        monthly_report=monthly_report,
        pending_reset_users=pending_reset_users,
    )


# ==========================================
# FORGOT PASSWORD (admin-issued reset code)
# ==========================================

@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    """User requests a reset code; the code is issued by an admin
    on the dashboard and relayed to the user in person."""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        user = User.query.filter_by(username=username).first()

        # Tell every Admin/HR that this user needs a reset code, so they
        # can issue one from the dashboard.
        if user:
            from models.notification import Notification

            message = (
                f"'{user.username}' requested a password reset code. "
                "Issue one from the dashboard (Reset Code section)."
            )
            admins = User.query.filter(User.role.in_(("admin", "hr"))).all()
            for admin_user in admins:
                db.session.add(Notification(
                    user_id=admin_user.id,
                    title="Password Reset Request",
                    message=message,
                    notification_type="Password Reset",
                    is_read=False,
                ))
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()

        # Always show the same message so accounts can't be enumerated
        flash(
            "If that account exists, ask an administrator for your "
            "6-digit reset code, then continue below.",
            "info",
        )
        return render_template("auth/forgot_password.html", reset_username=username)

    return render_template("auth/forgot_password.html")


@auth_bp.route("/reset-password", methods=["GET", "POST"])
def reset_password():
    """Reset the password using username + the admin-issued 6-digit code."""
    username = request.form.get("username", "").strip() if request.method == "POST" \
        else request.args.get("username", "").strip()

    if request.method == "POST":
        code = request.form.get("code", "").strip()
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        user = User.query.filter_by(username=username).first()

        if not user or not user.reset_code:
            flash("No password reset is pending for this account.", "danger")
        elif user.reset_code_expires and user.reset_code_expires < datetime.now():
            flash("This reset code has expired. Ask for a new one.", "danger")
        elif code != user.reset_code:
            flash("Incorrect reset code. Please try again.", "danger")
        elif len(new_password) < 8:
            flash("New password must contain at least 8 characters.", "danger")
        elif new_password != confirm_password:
            flash("Passwords do not match.", "danger")
        else:
            try:
                user.set_password(new_password)
                user.reset_code = None
                user.reset_code_expires = None
                db.session.commit()
                flash("Password reset successfully! You can now log in.", "success")
                return redirect(url_for("auth.login"))
            except Exception:
                db.session.rollback()
                flash("Unable to reset the password. Please try again.", "danger")

    return render_template("auth/reset_password.html", reset_username=username)


@auth_bp.route("/admin/reset-password", methods=["POST"])
@login_required
def admin_reset_password():
    """Admin sets a new password directly for a user who requested a reset."""
    if current_user.role != "admin":
        flash("Only administrators can reset user passwords.", "danger")
        return redirect(url_for("auth.dashboard"))

    username = request.form.get("username", "").strip()
    new_password = request.form.get("new_password", "")
    confirm_password = request.form.get("confirm_password", "")
    user = User.query.filter_by(username=username).first()

    if not user:
        flash(f"No account found with the username '{username}'.", "danger")
    elif len(new_password) < 8:
        flash("New password must contain at least 8 characters.", "danger")
    elif new_password != confirm_password:
        flash("Passwords do not match.", "danger")
    elif user.id == current_user.id:
        flash("Use 'Change Password' in the Account menu to change your own password.", "warning")
    else:
        try:
            user.set_password(new_password)
            # Clear any pending reset code — the password is already fixed.
            user.reset_code = None
            user.reset_code_expires = None
            db.session.commit()

            # Let the user know their password was changed by an admin.
            from routes.requests import notify_user
            notify_user(
                user.id,
                "Password Reset by Admin",
                "An administrator has reset your password. "
                "Please log in with the new password you were given.",
                notification_type="Password Reset",
            )
            db.session.commit()

            flash(f"Password for '{username}' has been reset successfully.", "success")
        except Exception:
            db.session.rollback()
            flash("Unable to reset the password. Please try again.", "danger")

    return redirect(url_for("auth.dashboard"))


@auth_bp.route("/admin/issue-reset-code", methods=["POST"])
@login_required
def admin_issue_reset_code():
    """Admin generates a 6-digit reset code for a user (shown once)."""
    if current_user.role != "admin":
        flash("Only administrators can issue reset codes.", "danger")
        return redirect(url_for("auth.dashboard"))

    username = request.form.get("username", "").strip()
    user = User.query.filter_by(username=username).first()

    if not user:
        flash(f"No account found with the username '{username}'.", "danger")
    else:
        import secrets
        code = f"{secrets.randbelow(1000000):06d}"  # zero-padded 6 digits
        try:
            user.reset_code = code
            user.reset_code_expires = datetime.now() + timedelta(minutes=30)
            db.session.commit()
            flash(
                f"Reset code for '{username}': {code} "
                "(valid for 30 minutes — share it with the user securely).",
                "success",
            )
        except Exception:
            db.session.rollback()
            flash("Unable to generate a reset code. Please try again.", "danger")

    return redirect(url_for("auth.dashboard"))
