#Elo Lifts frontend pages (Sprint 1, basic version)

#users, exercises and lifts all come from the db (models.py)
#rank = squat + bench + deadlift total, the rules are in ranking.py

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import wraps
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import LoginManager, current_user, login_required, login_user, logout_user
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import joinedload
from werkzeug.security import check_password_hash, generate_password_hash

from database import (add_comparison_member, delete_lift, get_best_lift, get_big3_bests, get_comparison_group,
                      get_flagged_lifts, get_leaderboard, get_rank_summary, refresh_user_rank,
                      remove_comparison_member, search_users, update_lift_status)
from models import Exercise, LiftLog, User, db
from ranking import RANKED_EXERCISES, estimate_1rm

from .radar import radar_chart

bp = Blueprint("frontend", __name__, template_folder="templates")

# this gets attached to the app in app.py
login_manager = LoginManager()
login_manager.login_view = "frontend.login"  # @login_required sends you here if you're not logged in

EMAIL_TAKEN = "An account with that email already exists."


@bp.app_template_filter("lb")
def format_lb(value):
    # for showing weights in templates. {{ total|lb }} makes 1250.0 -> "1,250" and leaves 157.5 as "157.5"
    return f"{value:,.1f}".removesuffix(".0")


@login_manager.user_loader
def load_user(user_id):
    # runs every request to get the User from the session cookie
    # returning None for suspended users logs them out next time they load a page
    user = db.session.get(User, int(user_id))
    return user if user is not None and user.is_active else None


def get_current_user():
    # only used on @login_required pages so there's always a logged in user here
    return current_user


def admin_required(view):
    # put @admin_required on a route instead of @login_required to make it admins only
    # not logged in -> login page, logged in but not an admin -> 403 Forbidden
    @wraps(view)
    @login_required
    def wrapper(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)
    return wrapper


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("frontend.dashboard"))
    message = None
    status = 200
    if request.method == "POST":
        user = find_user_by_email(normalize_email(request.form.get("email")))
        password = request.form.get("password", "")
        # same error for wrong email or wrong password so nobody can use this to check which emails have accounts
        if user is None or not user.password_hash or not check_password_hash(user.password_hash, password):
            message, status = "Incorrect email or password.", 401
        elif not login_user(user, remember=request.form.get("remember") == "on"):
            message, status = "This account has been suspended.", 403
        else:
            return redirect(safe_next_url(request.args.get("next")))
    return render_template("frontend/login.html", message=message, hide_nav=True), status


@bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("frontend.dashboard"))
    message = None
    status = 200
    if request.method == "POST":
        user, message, status = create_account(request.form)
        if user is not None:
            login_user(user)
            return redirect(url_for("frontend.dashboard"))
    return render_template("frontend/register.html", message=message, hide_nav=True), status


@bp.route("/logout")
def logout():
    logout_user()
    flash("You've been logged out.")
    return redirect(url_for("frontend.login"))


@bp.route("/dashboard")
@login_required
def dashboard():
    user = get_current_user()
    lifts = (
        LiftLog.query.options(joinedload(LiftLog.exercise))
        .filter_by(user_id=user.user_id)
        .order_by(LiftLog.logged_at.desc(), LiftLog.log_id.desc())
        .limit(10)
        .all()
    )

    # big 3 cards
    best = {}
    for exercise in Exercise.query.filter(Exercise.exercise_name.in_(RANKED_EXERCISES)):
        best[exercise.exercise_name] = get_best_lift(user.user_id, exercise.exercise_id)

    # a lift in the log gets a PR badge if it's still their best for that exercise
    pr_ids = []
    for lift in lifts:
        best_lift = get_best_lift(user.user_id, lift.exercise_id)
        if best_lift and best_lift.log_id == lift.log_id:
            pr_ids.append(lift.log_id)

    return render_template("frontend/dashboard.html", rank=get_rank_summary(user.user_id), best=best,
                           lifts=lifts, pr_ids=pr_ids, lifters=len(get_leaderboard()))


@bp.route("/log", methods=["GET", "POST"])
@login_required
def log_lift():
    user = get_current_user()
    message = None
    status = 200
    if request.method == "POST":
        message, status = save_lift(user, request.form)
        if message is None:
            return redirect(url_for("frontend.dashboard"))

    # which exercise is picked (the exercise buttons are links with ?exercise_id=)
    if request.method == "POST":
        picked_id = request.form.get("exercise_id", type=int)
    else:
        picked_id = request.args.get("exercise_id", type=int)
    exercises = Exercise.query.order_by(Exercise.exercise_id).all()
    selected = exercises[0] if exercises else None
    for exercise in exercises:
        if exercise.exercise_id == picked_id:
            selected = exercise

    best = None
    best_1rm = None
    if selected:
        best = get_best_lift(user.user_id, selected.exercise_id)
        if best:
            best_1rm = estimate_1rm(best.weight_lb, best.reps)

    # keep what they typed if saving failed, or fill in the weight from a quick weight button
    if request.method == "POST":
        weight = request.form.get("weight_lb", "")
        reps = request.form.get("reps", "")
    else:
        weight = request.args.get("weight", "")
        reps = 5

    return render_template("frontend/log_lift.html", exercises=exercises, selected=selected, best=best,
                           best_1rm=best_1rm, weight=weight, reps=reps, message=message), status


@bp.route("/leaderboard")
@login_required
def leaderboard():
    user = get_current_user()
    scope = request.args.get("scope", "all")
    rows = get_leaderboard()

    if scope == "friends":
        #comparison group
        group_ids = [user.user_id]
        for member in get_comparison_group(user.user_id):
            group_ids.append(member.member_id)
        rows = [row for row in rows if row["user_id"] in group_ids]

    podium = []
    if scope == "all" and len(rows) >= 3:
        podium = rows[:3]

    bests = get_big3_bests([row["user_id"] for row in rows])
    return render_template("frontend/leaderboard.html", user=user, rows=rows, bests=bests,
                           podium=podium, scope=scope)


@bp.route("/profile")
@login_required
def profile():
    user = get_current_user()
    # best set for every exercise they've done
    prs = []
    for exercise in Exercise.query.order_by(Exercise.exercise_id):
        best = get_best_lift(user.user_id, exercise.exercise_id)
        if best:
            prs.append(best)
    return render_template("frontend/profile.html", user=user, rank=get_rank_summary(user.user_id),
                           prs=prs, radar=radar_chart(user.user_id))


@bp.route("/friends")
@login_required
def friends():
    user = get_current_user()
    q = request.args.get("q", "").strip()

    # leaderboard rows by user id so each friend can show their rank and total
    board = {}
    for row in get_leaderboard():
        board[row["user_id"]] = row

    member_ids = []
    members = []
    for member in get_comparison_group(user.user_id):
        member_ids.append(member.member_id)
        members.append(board[member.member_id])

    results = []
    if q:
        for found in search_users(q):
            if found.user_id != user.user_id:
                results.append(board[found.user_id])

    return render_template("frontend/friends.html", q=q, members=members, member_ids=member_ids,
                           results=results)


@bp.route("/friends/add", methods=["POST"])
@login_required
def add_friend():
    user = get_current_user()
    member_id = request.form.get("member_id", type=int)
    if member_id and member_id != user.user_id and db.session.get(User, member_id):
        try:
            add_comparison_member(user.user_id, member_id)
        except IntegrityError:
            # already in their group
            db.session.rollback()
    return redirect(url_for("frontend.friends", q=request.form.get("q", "")))


@bp.route("/friends/remove", methods=["POST"])
@login_required
def remove_friend():
    member_id = request.form.get("member_id", type=int)
    if member_id:
        remove_comparison_member(get_current_user().user_id, member_id)
    return redirect(url_for("frontend.friends"))


# admin pages. all of these use @admin_required, hiding the nav links isn't enough on its own

REVIEW_DECISIONS = ("approved", "rejected")
ROLES = ("user", "admin")


@bp.route("/admin/lifts")
@admin_required
def admin_lifts():
    lifts = get_flagged_lifts()
    usernames = dict(
        db.session.query(User.user_id, User.username)
        .filter(User.user_id.in_({lift.user_id for lift in lifts}))
    )
    rows = [
        {"log_id": lift.log_id, "username": usernames.get(lift.user_id),
         "logged_at": format_date(lift.logged_at), "exercise_name": lift.exercise.exercise_name,
         "weight_lb": lift.weight_lb, "reps": lift.reps}
        for lift in lifts
    ]
    return render_template("frontend/admin_lifts.html", lifts=rows)


@bp.route("/admin/lifts/<int:log_id>", methods=["POST"])
@admin_required
def review_lift(log_id):
    decision = request.form.get("review_status")
    if decision not in REVIEW_DECISIONS:
        abort(400)
    try:
        # this also redoes the lifter's rank, since approved lifts count and rejected ones don't
        lift = update_lift_status(log_id, decision)
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Failed to review lift %s", log_id)
        flash("Unable to update that lift right now.")
        return redirect(url_for("frontend.admin_lifts"))
    if lift is None:
        abort(404)
    flash(f"Lift {decision}.")
    return redirect(url_for("frontend.admin_lifts"))


@bp.route("/admin/lifts/<int:log_id>/delete", methods=["POST"])
@admin_required
def remove_lift(log_id):
    # the delete buttons send the page they're on as "next" so we go back to it
    next_url = request.form.get("next")
    back = safe_next_url(next_url) if next_url else url_for("frontend.admin_lifts")
    try:
        deleted = delete_lift(log_id)
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Failed to delete lift %s", log_id)
        flash("Unable to delete that lift right now.")
        return redirect(back)
    if not deleted:
        abort(404)
    flash("Lift deleted.")
    return redirect(back)


@bp.route("/admin/users")
@admin_required
def admin_users():
    query = request.args.get("q", "").strip()
    users = search_users(query) if query else User.query.all()
    users.sort(key=lambda user: (user.username or "").lower())
    return render_template("frontend/admin_users.html", users=users, query=query)


@bp.route("/admin/users/<int:user_id>/suspend", methods=["POST"])
@admin_required
def set_suspended(user_id):
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    if user.user_id == current_user.user_id:
        flash("You can't suspend your own account.")
        return redirect(url_for("frontend.admin_users"))
    suspend = request.form.get("suspended") == "1"
    if suspend and user.is_admin:
        flash(f"Demote {user.username} before suspending them.")
        return redirect(url_for("frontend.admin_users"))

    # the user gets logged out on their next page load (load_user checks is_active)
    user.suspended = suspend
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Failed to change suspension for user %s", user_id)
        flash("Unable to update that user right now.")
        return redirect(url_for("frontend.admin_users"))
    flash(f"{user.username} {'suspended' if user.suspended else 'unsuspended'}.")
    return redirect(url_for("frontend.admin_users"))


@bp.route("/admin/users/<int:user_id>/role", methods=["POST"])
@admin_required
def set_role(user_id):
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    role = request.form.get("role")
    if role not in ROLES:
        abort(400)
    # stops an admin from locking themselves out by accident
    if user.user_id == current_user.user_id:
        flash("You can't change your own role.")
        return redirect(url_for("frontend.admin_users"))

    user.role = role
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Failed to change role for user %s", user_id)
        flash("Unable to update that user right now.")
        return redirect(url_for("frontend.admin_users"))
    flash(f"{user.username} is now {'an admin' if user.is_admin else 'a regular user'}.")
    return redirect(url_for("frontend.admin_users"))


@bp.route("/admin/users/<int:user_id>/lifts")
@admin_required
def admin_user_lifts(user_id):
    lifter = db.session.get(User, user_id)
    if lifter is None:
        abort(404)
    lifts = (
        LiftLog.query.options(joinedload(LiftLog.exercise))
        .filter_by(user_id=user_id)
        .order_by(LiftLog.logged_at.desc(), LiftLog.log_id.desc())
        .all()
    )
    rows = [
        {"log_id": lift.log_id, "logged_at": format_date(lift.logged_at),
         "exercise_name": lift.exercise.exercise_name, "weight_lb": lift.weight_lb,
         "reps": lift.reps, "review_status": lift.review_status}
        for lift in lifts
    ]
    return render_template("frontend/admin_user_lifts.html", lifter=lifter, lifts=rows)


def normalize_email(email):
    # lowercase it so "Bob@x.com" and "bob@x.com" are the same account
    return (email or "").strip().lower()


def find_user_by_email(email):
    if not email:
        return None
    # lower() here too in case of old rows added by hand before we started lowercasing emails
    return User.query.filter(func.lower(User.email) == email).first()


def create_account(form):
    """Checks the sign up form and makes the user. Returns (user, None, None) or (None, error msg, status)."""
    username = form.get("username", "").strip()
    email = normalize_email(form.get("email"))
    password = form.get("password", "")

    if not 3 <= len(username) <= 30:
        return None, "Username must be 3 to 30 characters.", 400
    # users.email is VARCHAR(100)
    if len(email) > 100 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return None, "Please enter a valid email address.", 400
    if len(password) < 8:
        return None, "Password must be at least 8 characters.", 400
    if find_user_by_email(email) is not None:
        return None, EMAIL_TAKEN, 409

    user = User(username=username, email=email, password_hash=generate_password_hash(password))
    try:
        db.session.add(user)
        db.session.commit()
    except IntegrityError:
        # someone else signed up with the same email in between our check and this insert (users.email is UNIQUE)
        db.session.rollback()
        return None, EMAIL_TAKEN, 409
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Failed to create account for %s", email)
        return None, "Unable to create your account right now.", 500
    return user, None, None


def safe_next_url(target):
    """Only follow ?next= if it points to our own site, otherwise the login page could send people anywhere."""
    if target and target.startswith("/") and "\\" not in target:
        parts = urlsplit(target)
        if not parts.scheme and not parts.netloc:
            return target
    return url_for("frontend.dashboard")


def save_lift(user, form):
    """Checks the log lift form and saves it. Returns (error msg, status), or (None, None) if it worked."""
    # form field names match the lift_logs columns (exercise_id, weight_lb, reps)
    exercise_id = form.get("exercise_id", type=int)
    if exercise_id is None or db.session.get(Exercise, exercise_id) is None:
        return "Please choose an exercise from the list.", 400

    try:
        weight = Decimal(form.get("weight_lb", ""))
    except InvalidOperation:
        return "Weight must be a positive number.", 400
    if not weight.is_finite() or weight <= 0 or weight > Decimal("999999.99"):
        return "Weight must be a positive number no greater than 999999.99.", 400

    reps = form.get("reps", type=int)
    if reps is None or reps <= 0:
        return "Reps must be a positive whole number.", 400

    lift = LiftLog(
        user_id=user.user_id,
        exercise_id=exercise_id,
        weight_lb=weight,
        reps=reps,
        logged_at=datetime.now(timezone.utc).replace(tzinfo=None),
        review_status="pending" if weight > 1000 else "normal",
    )
    try:
        db.session.add(lift)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Failed to save lift log for user %s", user.user_id)
        return "Unable to save lift right now.", 500

    # a new PR might bump them up a rank. pages calculate rank from the lifts anyway,
    # so if this fails the lift is still saved and users.rank is just out of date
    try:
        refresh_user_rank(user.user_id)
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Lift saved but rank update failed for user %s", user.user_id)
    return None, None


@bp.app_template_filter("day")
def format_date(logged_at):
    #logged_at is UTC so convert it to the server's local time for display
    local = logged_at.replace(tzinfo=timezone.utc).astimezone()
    return f"{local:%b} {local.day}"