#Elo Lifts frontend pages (Sprint 1, basic version)

#users, exercises and lifts all come from the db (models.py)
#rank = squat + bench + deadlift total, the rules are in ranking.py

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for
from flask_login import LoginManager, current_user, login_required, login_user, logout_user
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.security import check_password_hash, generate_password_hash

from database import (add_comparison_member, get_comparison_group, get_leaderboard, get_rank_summary,
                      refresh_user_rank, remove_comparison_member)
from models import Exercise, LiftLog, User, db

from . import views
from .rank_display import rank_slug

bp = Blueprint("frontend", __name__, template_folder="templates")

# this gets attached to the app in app.py
login_manager = LoginManager()
login_manager.login_view = "frontend.login"  # @login_required sends you here if you're not logged in

EMAIL_TAKEN = "An account with that email already exists."


@bp.app_template_filter("lb")
def format_lb(value):
    # for showing weights in templates. {{ total|lb }} makes 1250.0 -> "1,250" and leaves 157.5 as "157.5"
    return f"{value:,.1f}".removesuffix(".0")


# {{ "Gold II"|rank_slug }} -> "gold-2", the badge file name in static/badges
bp.app_template_filter("rank_slug")(rank_slug)


def rank_summary(user_id):
    """get_rank_summary, but only run once per request (the header and the page both need it)."""
    cache = g.setdefault("rank_summaries", {})
    if user_id not in cache:
        cache[user_id] = get_rank_summary(user_id)
    return cache[user_id]


@bp.app_context_processor
def inject_nav():
    # has_route lets base.html show menu links for pages that don't exist yet without crashing url_for
    context = {"has_route": lambda endpoint: endpoint in current_app.view_functions, "nav_user": None}
    if current_user.is_authenticated:
        summary = rank_summary(current_user.user_id)
        context["nav_user"] = {"username": current_user.username, "rank": summary["rank"],
                               "total": summary["total"]}
    return context


@login_manager.user_loader
def load_user(user_id):
    # runs every request to get the User from the session cookie
    # returning None for suspended users logs them out next time they load a page
    user = db.session.get(User, int(user_id))
    return user if user is not None and user.is_active else None


def get_current_user():
    # only used on @login_required pages so there's always a logged in user here
    return current_user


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
    summary = rank_summary(user.user_id)
    log = views.lift_log(user.user_id, 5)  # newest one is the "Last lift" card, the next 4 the Lift Log
    return render_template("frontend/dashboard.html", hero=views.hero(summary), stats=views.stats(user.user_id),
                           last_lift=log[0] if log else None, log=log[1:], cards=views.rack_cards(user.user_id),
                           board={"position": summary["position"], "lifters": len(get_leaderboard()),
                                  "total": summary["total"]})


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
    # which exercise the page is for: a chip link (?exercise_id=), the dropdown's "Show" button
    # (?exercise_id_other=), or what was just posted if saving failed
    source = request.form if request.method == "POST" else request.args
    wanted = source.get("exercise_id_other", type=int) or source.get("exercise_id", type=int)
    page = views.log_page(user.user_id, wanted)
    # after a failed save, refill what they typed; on a fresh load use the exercise's last set
    refill = request.form if request.method == "POST" else {}
    return render_template("frontend/log_lift.html", page=page, refill=refill, message=message), status


@bp.route("/leaderboard")
@login_required
def leaderboard():
    scope = "friends" if request.args.get("scope") == "friends" else "all"
    q = request.args.get("q", "").strip()
    return render_template("frontend/leaderboard.html", scope=scope, q=q,
                           board=views.board(get_current_user().user_id, scope, q))


@bp.route("/profile")
@login_required
def profile():
    user = get_current_user()
    return render_template("frontend/profile.html", user=user, rank=rank_summary(user.user_id),
                           page=views.profile_page(user.user_id))


@bp.route("/profile/edit", methods=["GET", "POST"])
@login_required
def edit_profile():
    user = get_current_user()
    message = None
    status = 200
    if request.method == "POST":
        message, status = update_profile(user, request.form)
        if message is None:
            flash("Profile saved.")
            return redirect(url_for("frontend.profile"))
    return render_template("frontend/edit_profile.html", user=user, message=message), status


@bp.route("/friends")
@login_required
def friends():
    q = request.args.get("q", "").strip()
    return render_template("frontend/friends.html", q=q, page=views.friends_page(get_current_user().user_id, q))


@bp.route("/friends/add", methods=["POST"])
@login_required
def add_friend():
    me = get_current_user()
    member_id = request.form.get("member_id", type=int)
    if member_id is None or db.session.get(User, member_id) is None:
        flash("That lifter doesn't exist.", "error")
    elif member_id == me.user_id:
        flash("You're already on your own Friends board.", "error")
    elif member_id not in {m.member_id for m in get_comparison_group(me.user_id)}:
        try:
            add_comparison_member(me.user_id, member_id)
        except IntegrityError:
            # added twice at once (double tap): the row is already there, which is what they wanted
            db.session.rollback()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception("Failed to add friend %s for user %s", member_id, me.user_id)
            flash("Unable to add that lifter right now.", "error")
    return redirect(url_for("frontend.friends", q=request.form.get("q", "").strip() or None))


@bp.route("/friends/remove", methods=["POST"])
@login_required
def remove_friend():
    me = get_current_user()
    member_id = request.form.get("member_id", type=int)
    if member_id is not None:
        try:
            remove_comparison_member(me.user_id, member_id)
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception("Failed to remove friend %s for user %s", member_id, me.user_id)
            flash("Unable to remove that lifter right now.", "error")
    return redirect(url_for("frontend.friends", q=request.form.get("q", "").strip() or None))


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


def update_profile(user, form):
    """Checks the edit profile form and saves it. Returns (None, None) or (error msg, status)."""
    username = form.get("username", "").strip()
    if not 3 <= len(username) <= 30:  # same rule as create_account
        return "Username must be 3 to 30 characters.", 400

    new_password = form.get("new_password", "")
    if new_password:
        current = form.get("current_password", "")
        if not user.password_hash or not check_password_hash(user.password_hash, current):
            return "Current password is incorrect.", 400
        if len(new_password) < 8:
            return "New password must be at least 8 characters.", 400

    user.username = username
    if new_password:
        user.password_hash = generate_password_hash(new_password)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Failed to update profile for user %s", user.user_id)
        return "Unable to save your profile right now.", 500
    return None, None


def safe_next_url(target):
    """Only follow ?next= if it points to our own site, otherwise the login page could send people anywhere."""
    if target and target.startswith("/") and "\\" not in target:
        parts = urlsplit(target)
        if not parts.scheme and not parts.netloc:
            return target
    return url_for("frontend.dashboard")


def save_lift(user, form):
    """Checks the log lift form and saves it. Returns (error msg, status), or (None, None) if it worked."""
    # exercise: the checked chip, or the "Other exercise" dropdown
    exercise_id = form.get("exercise_id", type=int) or form.get("exercise_id_other", type=int)
    if exercise_id is None or db.session.get(Exercise, exercise_id) is None:
        return "Please choose an exercise from the list.", 400

    # weight: a typed "Other weight" wins over the lb buttons, and may be in kg
    try:
        typed = form.get("weight_other", "").strip()
        if typed:
            weight = Decimal(typed)
            if form.get("unit") == "kg":
                # nearest 0.5 lb (quantize(Decimal("0.5")) would round to 0.1, not halves)
                weight = (weight * Decimal("2.20462") * 2).quantize(Decimal("1")) / 2
        else:
            weight = Decimal(form.get("weight_lb", ""))
    except InvalidOperation:
        return "Weight must be a positive number.", 400
    if not weight.is_finite() or weight <= 0 or weight > Decimal("999999.99"):
        return "Weight must be a positive number no greater than 999999.99.", 400

    # blank sets means 1; a typed 0 or 21+ is an error rather than being quietly changed
    sets = form.get("sets", type=int)
    if sets is None and not form.get("sets", "").strip():
        sets = 1
    if sets is None or not 1 <= sets <= 20:
        return "Sets must be a whole number from 1 to 20.", 400

    reps = form.get("reps", type=int)
    if reps is None or reps <= 0:
        return "Reps must be a positive whole number.", 400

    lift = LiftLog(
        user_id=user.user_id,
        exercise_id=exercise_id,
        weight_lb=weight,
        reps=reps,
        sets=sets,
        logged_at=datetime.now(timezone.utc).replace(tzinfo=None),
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