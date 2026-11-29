"""The board's dashboard on the event list: per year (the last ten) the events and the participants, and
the open payments (the years with open ones, however old).

Participants are the registrations that weren't cancelled (storno). "Personen" counts everyone once
per year (and once in the total row); registrations of deleted accounts (user is NULL) can't be told
apart and count as one person each. Older events can still keep their participants in
Event.participants (converted when their orga page is opened): they count as participants, but have
no payment data, so they are never open payments.

Open payments: registrations not marked as paid, for events with costs; the amount is the event's costs.
"""
from collections import defaultdict
from decimal import Decimal

from .models import Event, MemberParticipant

SHOWN_YEARS = 10


def new_row():
    return {"events": 0, "registrations": 0, "people": set(), "open_count": 0, "open_amount": Decimal(0)}


def count(row, person):
    row["registrations"] += 1
    row["people"].add(person)


def event_dashboard():
    events = {e.pk: e for e in Event.objects.only("pk", "start_date", "costs")}
    year_of = {pk: e.start_date.year if e.start_date else None for pk, e in events.items()}
    rows = defaultdict(new_row)
    for year in year_of.values():
        rows[year]["events"] += 1

    known = set()  # (event, user) with a registration, so a legacy entry isn't counted twice
    for p in MemberParticipant.objects.values("pk", "event_id", "user_id", "payed", "storno"):
        known.add((p["event_id"], p["user_id"]))
        if p["storno"]:
            continue
        row = rows[year_of[p["event_id"]]]
        count(row, p["user_id"] if p["user_id"] is not None else ("deleted", p["pk"]))
        costs = events[p["event_id"]].costs
        if costs and not p["payed"]:
            row["open_count"] += 1
            row["open_amount"] += costs

    for event_id, user_id in Event.participants.through.objects.values_list("event_id", "user_id"):
        if (event_id, user_id) not in known:
            count(rows[year_of[event_id]], user_id)

    # newest year first, events without a date on top (as in the list below)
    years = [{"year": year, **row} for year, row in sorted(rows.items(), key=lambda item: item[0] or 9999, reverse=True)]
    # the participation table: the last ten years (and the events without a date); open payments: all years
    shown = [row for row in years if row["year"] is None] + [row for row in years if row["year"] is not None][:SHOWN_YEARS]
    total, total_shown = new_row(), new_row()
    for target, source in ((total, years), (total_shown, shown)):
        for row in source:
            for key in ("events", "registrations", "open_count", "open_amount"):
                target[key] += row[key]
            target["people"] |= row["people"]
    for row in years + [total, total_shown]:
        row["people"] = len(row["people"])
        row["per_event"] = round(row["registrations"] / row["events"], 1) if row["events"] else 0
    return {
        "dashboard_years": shown,
        "dashboard_total": total_shown,
        # only the years in which something is still open
        "dashboard_open": [row for row in years if row["open_count"]],
        "dashboard_open_total": total,
    }
