"""Page helpers for the Draft D templates. Read-only: they query models.py / ranking.py and build plain dicts.

Routes in __init__.py stay thin and pass these dicts straight to the templates.
"""
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func
from sqlalchemy.orm import joinedload

from database import get_best_lift, get_big3_bests, get_comparison_group, get_leaderboard, search_users
from models import Exercise, LiftLog, User, db
from ranking import COUNTED_STATUSES, RANK_THRESHOLDS, RANKED_EXERCISES, estimate_1rm, rank_for_total

from .rank_display import lift_rank, rank_slug

QUICK_PICKS_NEW = [(Decimal(45), "Bar"), (Decimal(95), ""), (Decimal(135), "1 plate"), (Decimal(185), "")]
QUICK_PICK_STEPS = [(Decimal(-5), "−5"), (Decimal(0), "Last"), (Decimal(5), "+5"), (Decimal(10), "+10")]


# ---------- dates ----------

def to_local(dt):
    # logged_at is stored as naive UTC, so convert it to the server's local time for display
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
            # third item: how much the e1RM went up, for the "PR +N lb" chip on the Last lift card
            chips[lift.log_id] = ("pr", "PR", e1rm - best_e1rm[ex])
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


# ---------- Dashboard ----------

def hero(summary):
    """The rank block: rank, badge slug, total, progress, and the floors either side for the scale labels."""
    floors = dict(RANK_THRESHOLDS)
    return {
        "rank": summary["rank"],
        "slug": rank_slug(summary["rank"]),
        "total": summary["total"],
        "next_rank": summary["next_rank"],
        "lb_to_next": summary["lb_to_next"],
        "progress_pct": max(0, min(100, summary["progress_pct"])),
        "floor": floors[summary["rank"]],
        "next_floor": floors.get(summary["next_rank"]),
    }


def rack_cards(user_id):
    """One card per Big 3 lift: best set, e1RM and that lift's own rank, or None for 'No lift yet'."""
    ids = {ex.exercise_name: ex.exercise_id
           for ex in Exercise.query.filter(Exercise.exercise_name.in_(RANKED_EXERCISES))}
    cards = []
    for name in RANKED_EXERCISES:
        best = get_best_lift(user_id, ids[name]) if name in ids else None
        card = {"exercise_name": name, "exercise_id": ids.get(name), "best": None}
        if best is not None:
            e1rm = estimate_1rm(best.weight_lb, best.reps)
            card["best"] = {"weight_lb": best.weight_lb, "sets": best.sets or 1, "reps": best.reps,
                            "e1rm": e1rm, "rank": lift_rank(name, e1rm)}
        cards.append(card)
    return cards


def lift_log(user_id, limit):
    """The newest `limit` counted lifts as lane rows, each with its chip against earlier sets of that exercise."""
    lifts = (LiftLog.query.options(joinedload(LiftLog.exercise))
             .filter(LiftLog.user_id == user_id, LiftLog.review_status.in_(COUNTED_STATUSES))
             .order_by(LiftLog.logged_at, LiftLog.log_id).all())
    chips = result_chips(lifts)
    return [lane_row(lift, chips[lift.log_id]) for lift in reversed(lifts[-limit:])] if limit else []


def week_start(now=None):
    """Local midnight on this week's Monday, as naive UTC to compare with logged_at."""
    now = now or datetime.now().astimezone()
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return monday.astimezone(timezone.utc).replace(tzinfo=None)


def short_lb(total):
    """lb moved: 31,240 -> ('31.2', 'k'); under 10,000 stays whole, e.g. ('8,450', '')."""
    if total > 10000:
        return f"{total / 1000:.1f}".removesuffix(".0"), "k"
    return f"{total:,.0f}", ""


def stats(user_id, now=None):
    """PRs in the last 30 days, sessions this week (distinct local days since Monday), lb moved this week."""
    now = now or datetime.now().astimezone()
    lifts = (LiftLog.query
             .filter(LiftLog.user_id == user_id, LiftLog.review_status.in_(COUNTED_STATUSES))
             .order_by(LiftLog.logged_at, LiftLog.log_id).all())
    chips = result_chips(lifts)
    month_ago = (now - timedelta(days=30)).astimezone(timezone.utc).replace(tzinfo=None)
    monday = week_start(now)
    this_week = [lift for lift in lifts if lift.logged_at >= monday]
    moved = sum((Decimal(lift.weight_lb) * lift.reps * (lift.sets or 1) for lift in this_week), Decimal(0))
    return {
        "prs_30d": sum(1 for lift in lifts if lift.logged_at >= month_ago and (chips[lift.log_id] or ("",))[0] == "pr"),
        "sessions_week": len({to_local(lift.logged_at).date() for lift in this_week}),
        "moved_week": short_lb(moved),
    }


# ---------- Big 3 board ----------

def whole_lb(value):
    return int(Decimal(value).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def place_rows(rows):
    """Number rows 1..n by total, ties sharing a place (same rule as get_leaderboard)."""
    for i, row in enumerate(rows):
        row["position"] = rows[i - 1]["position"] if i > 0 and row["total"] == rows[i - 1]["total"] else i + 1
    return rows


def board(me_id, scope="all", q="", top=10):
    """Leaderboard view: podium (top 3), list items ('row', row) / ('gap', None), and whether a Friends view is empty."""
    rows = [dict(row) for row in get_leaderboard()]
    if scope == "friends":
        ids = {member.member_id for member in get_comparison_group(me_id)} | {me_id}
        if len(ids) == 1:
            return {"podium": [], "items": [], "no_friends": True}
        rows = place_rows([row for row in rows if row["user_id"] in ids])

    bests = get_big3_bests([row["user_id"] for row in rows]) if rows else {}
    for row in rows:
        lifts = bests[row["user_id"]]
        row.update(squat=whole_lb(lifts["Back Squat"]), bench=whole_lb(lifts["Bench Press"]),
                   deadlift=whole_lb(lifts["Deadlift"]), me=row["user_id"] == me_id)

    if q:
        # search keeps everyone's real place
        rows = [row for row in rows if q.lower() in row["username"].lower()]

    podium = rows[:3] if not q and len(rows) >= 3 else []
    start = len(podium)
    visible = set(range(len(rows)))
    if scope == "all" and not q and len(rows) > top:
        # top 10 places (a tie at 10th shows everyone tied), then a ··· gap and your row with one either side
        me_index = next((i for i, row in enumerate(rows) if row["me"]), None)
        visible = {i for i, row in enumerate(rows) if row["position"] <= top}
        if me_index is not None:
            visible |= {me_index - 1, me_index, me_index + 1}
    items, previous = [], start - 1
    for i in range(start, len(rows)):
        if i in visible:
            if i != previous + 1:
                items.append(("gap", None))
            items.append(("row", rows[i]))
            previous = i
    return {"podium": podium, "items": items, "no_friends": False}


# ---------- Profile ----------

def best_by_exercise(lifts):
    """{exercise_id: best lift by e1RM}, latest date winning a tie."""
    best = {}
    for lift in lifts:
        key = (estimate_1rm(lift.weight_lb, lift.reps), lift.logged_at)
        if lift.exercise_id not in best or key > best[lift.exercise_id][0]:
            best[lift.exercise_id] = (key, lift)
    return {ex_id: lift for ex_id, (_, lift) in best.items()}


def profile_page(user_id, now=None):
    """Identity line, the Big 3 lift ranks, best sets of other lifts, and the PR board."""
    now = now or datetime.now().astimezone()
    lifts = (LiftLog.query.options(joinedload(LiftLog.exercise))
             .filter(LiftLog.user_id == user_id, LiftLog.review_status.in_(COUNTED_STATUSES))
             .order_by(LiftLog.logged_at, LiftLog.log_id).all())
    best = best_by_exercise(lifts)
    by_name = {lift.exercise.exercise_name: lift for lift in best.values()}

    lift_ranks = []
    for name in RANKED_EXERCISES:
        lift = by_name.get(name)
        e1rm = estimate_1rm(lift.weight_lb, lift.reps) if lift else None
        lift_ranks.append({"exercise_name": name, "e1rm": e1rm, "rank": lift_rank(name, e1rm) if lift else None})

    others = sorted((lift for name, lift in by_name.items() if name not in RANKED_EXERCISES),
                    key=lambda lift: lift.exercise.exercise_name)
    other_lifts = [{"exercise_name": lift.exercise.exercise_name, "weight_lb": lift.weight_lb,
                    "sets": lift.sets or 1, "reps": lift.reps} for lift in others]

    week_ago = (now - timedelta(days=7)).astimezone(timezone.utc).replace(tzinfo=None)
    prs = sorted(best.values(), key=lambda lift: (lift.logged_at, lift.log_id), reverse=True)
    pr_board = [{"exercise_name": lift.exercise.exercise_name, "weight_lb": lift.weight_lb, "reps": lift.reps,
                 "day": day_label(lift.logged_at, now),
                 "new": i == 0 and lift.logged_at >= week_ago}  # only the newest PR, and only if this week
                for i, lift in enumerate(prs)]

    return {"lift_count": len(lifts), "since": f"{to_local(lifts[0].logged_at):%b %Y}" if lifts else None,
            "lift_ranks": lift_ranks, "other_lifts": other_lifts, "pr_board": pr_board}


# ---------- Friends ----------

def lifted_label(dt, now=None):
    """'lifted today', 'lifted yesterday', 'lifted Sun', 'lifted Nov 26', or 'no lifts yet'."""
    if dt is None:
        return "no lifts yet"
    day = day_label(dt, now)
    return f"lifted {day.lower() if day in ('Today', 'Yesterday') else day}"


def friends_page(me_id, q=""):
    """Your friends (rank, total, last lifted) and, with q, search results marked added or not."""
    friend_ids = {member.member_id for member in get_comparison_group(me_id)}
    results = [user for user in search_users(q) if user.user_id != me_id] if q else []
    friends = User.query.filter(User.user_id.in_(friend_ids)).all() if friend_ids else []

    ids = friend_ids | {user.user_id for user in results}
    bests = get_big3_bests(list(ids)) if ids else {}
    last_lifted = dict(db.session.query(LiftLog.user_id, func.max(LiftLog.logged_at))
                       .filter(LiftLog.user_id.in_(friend_ids)).group_by(LiftLog.user_id).all()) if friend_ids else {}

    def card(user):
        total = sum(bests[user.user_id].values())
        return {"user_id": user.user_id, "username": user.username, "total": total,
                "rank": rank_for_total(total)["rank"], "added": user.user_id in friend_ids,
                "lifted": lifted_label(last_lifted.get(user.user_id))}

    friend_cards = sorted((card(user) for user in friends), key=lambda c: (-c["total"], c["username"].lower()))
    return {"friends": friend_cards, "results": [card(user) for user in results]}
