"""Display helpers for draft"""
from decimal import Decimal

from ranking import rank_for_total

# share of a typical Big 3 total each lift carries; perlift rank = rank of (best / share)
LIFT_SHARE = {"Back Squat": Decimal("0.36"), "Bench Press": Decimal("0.25"), "Deadlift": Decimal("0.39")}


def lift_rank(exercise_name, best_lb):
    """Rank name for one Big 3 lift, or None for unranked exercises / no lift yet."""
    share = LIFT_SHARE.get(exercise_name)
    if share is None or not best_lb:
        return None
    return rank_for_total(Decimal(best_lb) / share)["rank"]


def rank_slug(rank_name):
    """'Gold II' -> 'gold-2', 'Olympian' -> 'olympian' (file names in static/badges)."""
    parts = rank_name.lower().split()
    if len(parts) == 1:
        return parts[0]
    return f"{parts[0]}-{ {'i': 1, 'ii': 2, 'iii': 3}[parts[1]] }"
