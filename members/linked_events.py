"""A public event and its internal event for members (Event.public_event): the participants of both.

Members sign up for the internal event, everyone else for the public one. Each participant list
also shows the people of the other event (members/snippets/linked_participants.html).
"""
from django.urls import reverse

from .models import MemberParticipant, Profile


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


def external_rows(public_event, with_contact):
    """The public sign-ups for the orga page of the internal event; contact details only for the board."""
    participants = public_event.eventparticipant_set.order_by("last_name", "first_name")
    return [
        {
            "name": f"{p.last_name}, {p.first_name}",
            "badge": "vermutlich Mitglied" if p.likely_member else "",
            "email": p.email if with_contact else "",
            "phone": (p.phone or "") if with_contact else "",
            "costs": p.invoice,
            "payed": p.payed,
            "notes": p.notes or "",
            "url": reverse("eventparticipant_update_field", args=[p.pk]),
        }
        for p in mark_likely_members(participants)
    ]


def member_rows(event):
    """The registered members (not the cancelled ones) for the list of the public event."""
    participants = (
        MemberParticipant.objects.filter(event=event, storno=False)
        .select_related("user__profile").order_by("user__last_name", "user__first_name")
    )
    return [
        {
            "name": f"{p.user.last_name}, {p.user.first_name}" if p.user else "Gekündigtes Mitglied",
            "badge": "verantwortlich" if p.responsible else "",
            "email": p.user.email if p.user else "",
            "phone": (p.user.profile.telephone or "") if p.user else "",
            "costs": event.costs,
            "payed": p.payed,
            "notes": p.notes or "",
            "url": reverse("ajax_update_memberparticipant"),
            "member_pk": p.pk,  # this view expects the id and "checked,text" as value
        }
        for p in participants
    ]
