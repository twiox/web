"""The participants of member events and public events, in one shape for the participant lists and the
check-in (members/snippets/participants_table.html, members/event_checkin.html).

A public event can have an internal event for members (Event.public_event): members sign up there,
everyone else for the public one. The lists and the check-in of both show the people of both.
"""
from django.urls import reverse

from .models import MemberParticipant, Profile, calculate_age


def _key(first_name, last_name, birthday):
    """Case and extra spaces don't matter."""
    names = [" ".join((name or "").casefold().split()) for name in (first_name, last_name)]
    return (*names, birthday.date())


def mark_likely_members(participants):
    """Sets likely_member on public sign-ups with the name and birthday of a member: they probably
    overlooked that members sign up internally. Only for the organisers, never shown publicly."""
    participants = list(participants)
    days = {p.birthday.date() for p in participants if p.birthday}
    known = {
        _key(profile.user.first_name, profile.user.last_name, profile.birthday)
        for profile in Profile.objects.filter(birthday__date__in=days).select_related("user")
    } if days else set()
    for p in participants:
        p.likely_member = p.birthday is not None and _key(p.first_name, p.last_name, p.birthday) in known
    return participants


def member_rows(event):
    """The members of an internal event, the cancelled ones last."""
    participants = (
        MemberParticipant.objects.filter(event=event).select_related("user__profile")
        .order_by("storno", "-responsible", "user__last_name", "user__first_name")
    )
    rows = []
    for p in participants:
        user, profile = p.user, p.user.profile if p.user else None
        rows.append({
            "pk": p.pk,
            "external": False,
            # registrations stay when an account is deleted, without the person
            "name": f"{user.last_name}, {user.first_name}" if user else "Gekündigtes Mitglied",
            "call_name": user.get_full_name() if user else "Gekündigtes Mitglied",
            "responsible": p.responsible and not p.storno,
            "storno": p.storno,
            "age": profile.age if profile else None,
            "birthday": profile.birthday if profile else None,
            "contact": [
                ("Kontaktperson", profile.parent, ""),
                ("E-Mail", user.email, "mailto:"),
                ("Telefon", profile.telephone, "tel:"),
                ("Notfallnummer", profile.parent_telnr, "tel:"),
            ] if user else None,
            "emergency": profile.parent_telnr if profile and profile.age is not None and profile.age < 18 else "",
            "checked_in": p.checked_in,
            "payed": p.payed,
            "owes": bool(event.costs) and not p.payed,
            "has_ticket": p.has_ticket,
            "notes": p.notes or "",
            "url": reverse("ajax_update_memberparticipant"),
        })
    return rows


def external_rows(public_event, board):
    """The public sign-ups; birthday, contact details and editing are for the board only."""
    participants = public_event.eventparticipant_set.order_by("last_name", "first_name")
    return [
        {
            "pk": p.pk,
            "external": True,
            "name": f"{p.last_name}, {p.first_name}",
            "call_name": f"{p.first_name} {p.last_name}",
            "likely_member": p.likely_member,
            "age": calculate_age(p.birthday) if p.birthday else None,
            "birthday": p.birthday if board else None,
            "contact": [
                ("E-Mail", p.email, "mailto:"),
                ("Telefon", p.phone, "tel:"),
                ("Stadt/Gruppe", p.contact, ""),
                ("Kosten", f"{p.invoice:.2f} €".replace(".", ",") if p.invoice else "kostenlos", ""),
                ("Rechnungsnummer", p.reference, ""),
                ("Werbeerlaubnis", "ja" if p.inform_ok else "nein", ""),
            ] if board else None,
            "can_edit": board,
            "checked_in": p.checked_in,
            "payed": p.payed,
            "owes": bool(p.invoice) and not p.payed,
            "notes": p.notes or "",
            "url": reverse("eventparticipant_update_field", args=[p.pk]),
        }
        for p in mark_likely_members(participants)
    ]


def participant_context(event, public_event, board):
    """Rows and counts for the pages of either event; members or externals is None without that event."""
    members = member_rows(event) if event else None
    externals = external_rows(public_event, board) if public_event else None
    active = [row for row in (members or []) + (externals or []) if not row.get("storno")]
    return {
        "members": members,
        "externals": externals,
        "show_ticket": bool(event and event.ask_ticket),
        "counts": {
            "active": len(active),
            "members": sum(not row["external"] for row in active),
            "externals": sum(row["external"] for row in active),
            "responsible": sum(row.get("responsible", False) for row in active),
            "payed": sum(row["payed"] for row in active),
            "ticket": sum(row.get("has_ticket", False) for row in active),
            "checked_in": sum(row["checked_in"] for row in active),
            "storno": len(members or []) + len(externals or []) - len(active),
        },
    }


def checkin_context(event, public_event, board):
    """Everyone expected on site, by first name."""
    context = participant_context(event, public_event, board)
    rows = [row for row in (context["members"] or []) + (context["externals"] or []) if not row.get("storno")]
    return {
        "rows": sorted(rows, key=lambda row: row["call_name"].casefold()),
        "count_checked_in": context["counts"]["checked_in"],
        "linked": bool(event and public_event),
    }
