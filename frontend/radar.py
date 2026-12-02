# radar chart ( values from get_best_lift + estimate_1rm)

import math

from database import get_best_lift
from models import Exercise
from ranking import estimate_1rm

SIZE = 340 # svg width/height
RADIUS = 110


def radar_chart(user_id):
    exercises = Exercise.query.order_by(Exercise.exercise_id).all()
    values = []
    for exercise in exercises:
        best = get_best_lift(user_id, exercise.exercise_id)
        values.append(estimate_1rm(best.weight_lb, best.reps) if best else 0)

    # outer ring = heaviest lift rounded up to the next 100 lbs
    top = max(100, math.ceil(max(values, default=0) / 100) * 100)
    centre = SIZE / 2

    def point(i, fraction):
        angle = -math.pi / 2 + 2 * math.pi * i / len(exercises)
        return (round(centre + RADIUS * fraction * math.cos(angle), 1),
                round(centre + RADIUS * fraction * math.sin(angle), 1))

    def outline(fraction):
        coords = []
        for i in range(len(exercises)):
            x, y = point(i, fraction)
            coords.append(f"{x},{y}")
        return " ".join(coords)

    axes = []
    for i, (exercise, value) in enumerate(zip(exercises, values)):
        label_x, label_y = point(i, 1.22)
        axes.append({"name": exercise.exercise_name, "value": value, "end": point(i, 1),
                     "dot": point(i, float(value) / top), "label": (label_x, label_y)})

    return {
        "size": SIZE,
        "centre": centre,
        "rings": [outline(f) for f in (0.25, 0.5, 0.75, 1)],
        "shape": " ".join(f"{a['dot'][0]},{a['dot'][1]}" for a in axes),
        "axes": axes,
        "top": top,
        "has_lifts": any(values),
    }
