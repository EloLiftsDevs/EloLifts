"""Page helpers for the Draft D templates. Read-only: they query models.py / ranking.py and build plain dicts.

Routes in __init__.py stay thin and pass these dicts straight to the templates.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func

from models import Exercise, LiftLog, db
from ranking import COUNTED_STATUSES, estimate_1rm

QUICK_PICKS_NEW = [(Decimal(45), "Bar"), (Decimal(95), ""), (Decimal(135), "1 plate"), (Decimal(185), "")]
QUICK_PICK_STEPS = [(Decimal(-5), "−5"), (Decimal(0), "Last"), (Decimal(5), "+5"), (Decimal(10), "+10")]


# ---------- dates ----------

def to_local(dt):
    # logged_at is stored as naive UTC (same conversion as format_date in __init__.py)
    return dt.replace(tzinfo=timezone.utc).astimezone()


def day_label(dt, now=None):
    """'Today', 'Yesterday', 'Sun' within 6 days, else 'Nov 19'."""
    local = to_local(dt)
    today = (now or datetime.now().astimezone()).date()
    age = (today - local.date()).days
    if age == 0:
        return "Today"
    if age == 1:
        return "Yesterday"
    if 1 < age <= 6:
        return f"{local:%a}"
    return f"{local:%b} {local.day}"


def when(dt, now=None):
    """'Today · 6:42 PM', 'Yesterday · …', 'Sun · 10:15 AM' within 6 days, else 'Nov 19'."""
    day = day_label(dt, now)
    if " " in day:  # "Nov 19": older than a week, no time
        return day
    return f"{day} · {to_local(dt).strftime('%I:%M %p').lstrip('0')}"


# ---------- numbers ----------

def plain(value):
    """Decimal -> form value without exponent or trailing zeros: 185.0 -> '185', 182.50 -> '182.5'."""
    return f"{Decimal(value).normalize():f}"


def signed_lb(diff):
    text = f"{abs(diff):,.1f}".removesuffix(".0")
    return f"+{text} lb" if diff > 0 else f"−{text} lb"


# ---------- lifts ----------

def counted_lifts(user_id, exercise_id=None):
    """The user's normal/approved lifts, oldest first."""
    query = LiftLog.query.filter(LiftLog.user_id == user_id, LiftLog.review_status.in_(COUNTED_STATUSES))
    if exercise_id is not None:
        query = query.filter(LiftLog.exercise_id == exercise_id)
    return query.order_by(LiftLog.logged_at, LiftLog.log_id).all()


def result_chips(lifts):
    """{log_id: (kind, text) or None} for lifts given oldest first. Each lift is compared with the earlier
    sets of the same exercise: pr beats every earlier e1RM, else up/eq/dn against the previous set's weight.
    An exercise's first set has nothing to compare with, so it gets no chip."""
    chips, best_e1rm, previous = {}, {}, {}
    for lift in lifts:
        ex = lift.exercise_id
        e1rm = estimate_1rm(lift.weight_lb, lift.reps)
        if ex not in previous:
            chips[lift.log_id] = None
        elif e1rm > best_e1rm[ex]:
            chips[lift.log_id] = ("pr", "PR")
        else:
            diff = Decimal(lift.weight_lb) - Decimal(previous[ex].weight_lb)
            chips[lift.log_id] = ("eq", "Matched") if diff == 0 else ("up" if diff > 0 else "dn", signed_lb(diff))
        best_e1rm[ex] = max(best_e1rm.get(ex, e1rm), e1rm)
        previous[ex] = lift
    return chips


def lane_row(lift, chip=None, name=None):
    """The dict the lane() macro reads."""
    return {"exercise_name": name or lift.exercise.exercise_name, "weight_lb": lift.weight_lb,
            "sets": lift.sets or 1, "reps": lift.reps, "when": when(lift.logged_at), "chip": chip}


# ---------- Log a Lift ----------

def recent_exercises(user_id, limit=4):
    """The user's most recently logged exercises, topped up with the first seeded ones."""
    last_logged = func.max(LiftLog.logged_at)
    ids = [row.exercise_id for row in
           db.session.query(LiftLog.exercise_id, last_logged.label("last"))
           .filter(LiftLog.user_id == user_id)
           .group_by(LiftLog.exercise_id).order_by(last_logged.desc()).limit(limit)]
    by_id = {ex.exercise_id: ex for ex in Exercise.query.filter(Exercise.exercise_id.in_(ids))} if ids else {}
    picks = [by_id[i] for i in ids if i in by_id]
    if len(picks) < limit:
        seeded = Exercise.query
        if ids:
            seeded = seeded.filter(Exercise.exercise_id.notin_(ids))
        picks += seeded.order_by(Exercise.exercise_id).limit(limit - len(picks)).all()
    return picks


def weight_picks(last_lift):
    """Four lb quick-pick buttons: around the last set, or bar / 95 / 1 plate / 185 with no history."""
    if last_lift is None:
        return [{"value": plain(w), "label": label, "default": False} for w, label in QUICK_PICKS_NEW]
    last = Decimal(last_lift.weight_lb)
    return [{"value": plain(last + step), "label": label, "default": step == 0}
            for step, label in QUICK_PICK_STEPS if last + step > 0]


def log_page(user_id, wanted_exercise_id=None):
    """Everything log_lift.html needs for the selected exercise."""
    picks = recent_exercises(user_id)
    exercises = Exercise.query.order_by(Exercise.exercise_name).all()
    selected = next((ex for ex in exercises if ex.exercise_id == wanted_exercise_id), None) or (picks[0] if picks else None)
    if selected is not None and selected not in picks:
        picks = picks + [selected]  # picked from the dropdown: it gets its own (checked) chip
    page = {"picks": picks, "exercises": exercises, "selected": selected, "weights": weight_picks(None),
            "sets": 1, "reps": 5, "last": None, "pr": None, "history": []}
    if selected is None:
        return page

    lifts = counted_lifts(user_id, selected.exercise_id)
    if not lifts:
        return page
    chips = result_chips(lifts)
    last = lifts[-1]
    pr = max(lifts, key=lambda lift: (estimate_1rm(lift.weight_lb, lift.reps), lift.logged_at))
    page.update(
        weights=weight_picks(last),
        sets=last.sets or 1,
        reps=last.reps,
        last={**lane_row(last, name=selected.exercise_name), "day": day_label(last.logged_at)},
        pr={**lane_row(pr, name=selected.exercise_name), "day": day_label(pr.logged_at),
            "next_try": plain(Decimal(pr.weight_lb) + 5)},
        history=[lane_row(lift, chips[lift.log_id], selected.exercise_name) for lift in reversed(lifts[-5:])],
    )
    return page
