"""The club in numbers, for "Unser Verein" on the interested page: members by age group (a doughnut),
the events of the last three years (a ring per year) and the training sessions per week (a ring of weekdays,
coloured by the age group a training is for).

Members are the profiles of active accounts, as on the board's dashboard (accounts/dashboard.py).
Only counts leave this module, nothing about single people.
"""
import math
from datetime import date

from members.models import Event, Profile, Session

# (label, lowest age, highest age, colour slot); the colours are the first three of the validated
# categorical palette (dark steps), see .club_stats in style.scss
AGE_GROUPS = [("Kinder", 0, 13, "a"), ("Jugendliche", 14, 17, "b"), ("Erwachsene", 18, 200, "c")]
WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
EVENT_YEARS = 3  # the events tile: this year and the two before
# radii of the event rings (viewBox 42 x 42): the outer edge (17.15 + 3.5 / 2) on the members doughnut's (15.915 + 6 / 2)
RING_OUTER, RING_STEP = 17.15, 5
DAY_GAP, TRAINING_GAP = 1.6, 0.8  # the training ring: gaps between days and between a day's trainings
# the training ring: as thin as the event rings (3.5), its outer edge on the others (17.15 + 3.5 / 2);
# the weekday labels inside it (its inner edge is at 15.4)
LABEL_RADIUS = 12.4
GAP = 0.8  # the gap between two doughnut segments, in % of the circle


def club_stats():
    members = list(Profile.objects.filter(user__is_active=True).only("birthday"))
    groups = [{"label": label, "color": color,
               "count": sum(1 for p in members if p.age is not None and low <= p.age <= high)}
              for label, low, high, color in AGE_GROUPS]
    unknown = sum(1 for p in members if p.age is None)
    if unknown:
        groups.append({"label": "ohne Angabe", "color": "none", "count": unknown})

    # doughnut: the circle has a circumference of 100 (r = 15.915), so lengths are percentages;
    # each segment starts where the one before ended, a small gap between them
    total = len(members)
    start = 0
    for group in groups:
        share = group["count"] / total * 100 if total else 0
        group["dash"] = max(share - GAP, 0) if len([g for g in groups if g["count"]]) > 1 else share
        group["rest"] = 100 - group["dash"]
        group["offset"] = 25 - start  # starts at 12 o'clock
        group["pct"] = round(share)
        start += share

    # trainings: per weekday the age groups they are for, in the order of AGE_GROUPS (mixed last)
    order = [color for _, _, _, color in AGE_GROUPS] + ["mixed"]
    per_day = {day: [] for day in WEEKDAYS}
    for session in Session.objects.only("day", "min_age", "max_age"):
        if session.day in per_day:
            per_day[session.day].append(age_group(session))
    for groups_of_day in per_day.values():
        groups_of_day.sort(key=order.index)
    week = week_ring(per_day)
    kinds = [(color, label) for label, _, _, color in AGE_GROUPS] + [("mixed", "Übergreifend")]
    session_kinds = [(color, label, sum(g.count(color) for g in per_day.values())) for color, label in kinds]

    # events: one ring per year, this year outside; the busiest year takes 3/4 of its circle
    this_year = date.today().year
    years = list(range(this_year, this_year - EVENT_YEARS, -1))
    per_year = {year: 0 for year in years}
    for start_date in Event.objects.filter(start_date__year__in=years).values_list("start_date", flat=True):
        per_year[start_date.year] += 1
    most = max(per_year.values(), default=0) or 1
    rings = [{"year": year, "count": per_year[year], "r": RING_OUTER - i * RING_STEP, "step": i,
              "arc": round(per_year[year] / most * 75, 2)} for i, year in enumerate(years)]

    return {
        "members_total": total,
        "age_groups": [g for g in groups if g["count"]],
        "sessions_total": sum(len(g) for g in per_day.values()),
        "session_kinds": [kind for kind in session_kinds if kind[2]],
        "week_days": week,
        "event_rings": rings,
    }


def age_group(item):
    """The colour slot of the age group a training is for; "mixed" if it is open to more than one."""
    low = item.min_age if item.min_age is not None else 0
    high = item.max_age if item.max_age is not None else 200
    covered = [color for _, group_low, group_high, color in AGE_GROUPS if low <= group_high and high >= group_low]
    return covered[0] if len(covered) == 1 else "mixed"


def week_ring(per_day):
    """The trainings as a ring: seven equal sections (Mo at 12 o'clock, clockwise), each split into
    one segment per training, coloured by its age group; the day's label inside the ring, at its section.
    per_day: {day: [colour slot per training]}. Lengths in % of the circle."""
    section = 100 / len(per_day)
    days = []
    for i, (day, colors) in enumerate(per_day.items()):
        count = len(colors)
        start = i * section
        usable = section - DAY_GAP
        segments = []
        for n, color in enumerate(colors):
            length = (usable - (count - 1) * TRAINING_GAP) / count
            begin = start + DAY_GAP / 2 + n * (length + TRAINING_GAP)
            segments.append({"color": color, "dash": round(length, 2), "rest": round(100 - length, 2), "offset": round(25 - begin, 2)})
        # the label at the middle of the section, inside the ring (angle 0 = 12 o'clock)
        angle = math.radians((start + section / 2) * 3.6)
        days.append({
            "day": day, "count": count, "segments": segments,
            "track": {"dash": round(usable, 2), "rest": round(100 - usable, 2), "offset": round(25 - start - DAY_GAP / 2, 2)},
            "x": round(21 + LABEL_RADIUS * math.sin(angle), 2), "y": round(21 - LABEL_RADIUS * math.cos(angle), 2),
        })
    return days
