from .forms import GroupEmailForm, QualificationForm, TrainerForm, TrainerSelfForm
from .models import TrainingSessionEntry, TrainingSessionInvoice, TrainingSessionParticipant, month_of
from django.contrib import messages
from django.shortcuts import render, get_object_or_404
from members.mailing import email_page, recipient, reply_addresses, send_form, trainer_copies, user_addresses
from members.models import Message, Qualification, Trainer, Session, Profile
from members.breadcrumbs import trail, with_von
from members.roles import BoardRequiredMixin, PrivilegedRequiredMixin, TrainerRequiredMixin, is_privileged, is_trainer
from public.models import TrialGroup
from public.trials import ACTIVE_GROUP_ORDER, annotate_groups, upcoming_trial_dates
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.views.generic import CreateView, DeleteView, UpdateView, ListView
from django.urls import reverse, reverse_lazy
from django.http import HttpResponseRedirect, JsonResponse
from django.contrib.auth.decorators import user_passes_test
from django.views.decorators.http import require_POST
from datetime import date, datetime, timedelta
from django.db.models import Count, Max, Q
from itertools import groupby



@user_passes_test(is_trainer)
def trainer_index(request):
    trainer = request.user.trainer
    entries = (
        TrainingSessionEntry.objects.filter(Q(trainer=trainer) | Q(cotrainer=trainer))
        .annotate(
            participant_count=Count("participant", distinct=True),
            invoice_count=Count("invoice", distinct=True),
        )
        .order_by("-date")
    )
    # grouped by year and month, newest first; entries without a date go last
    years = []
    for month, group in groupby(entries, key=lambda e: month_of(e.date) if e.date else None):
        group = list(group)
        year = month.year if month else None
        if not years or years[-1]["year"] != year:
            years.append({"year": year, "months": [], "count": 0, "unsent": 0})
        years[-1]["months"].append({
            "month": month,
            "entries": group,
            "unsent": sum(not e.billed for e in group),
        })
        years[-1]["count"] += len(group)
        years[-1]["unsent"] += sum(not e.billed for e in group)
    invoiced = invoiced_per_year(trainer)
    for group in years:
        group["invoiced"] = invoiced.get(group["year"], 0)
    return render(request, "trainer/trainer_index.html", {
        "years": years,
        "tae": tae_chart(trainer, date.today().year),
        **trail(request, "trainer", "Trainingstabellen", step="tabellen", fixed=True),
    })


MONTH_LABELS = ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]


def invoiced_per_year(trainer):
    """{year: TAE invoiced}, by the date of the invoice."""
    totals = {}
    for billed, money in TrainingSessionInvoice.objects.filter(trainer=trainer, date_billed__isnull=False).values_list("date_billed", "total_money"):
        totals[billed.year] = totals.get(billed.year, 0) + (money or 0)
    return totals


def tae_chart(trainer, year):
    """The trainer's TAE invoiced in the year, per month of the invoice: paid and still open. The
    highest month takes 85 % of the chart's height, so the number on top always fits."""
    months = [{"label": label, "paid": 0, "open": 0} for label in MONTH_LABELS]
    invoices = TrainingSessionInvoice.objects.filter(trainer=trainer, date_billed__year=year)
    for billed, paid, money in invoices.values_list("date_billed", "date_payed", "total_money"):
        months[billed.month - 1]["paid" if paid else "open"] += money or 0
    top = max((m["paid"] + m["open"] for m in months), default=0) or 1
    for m in months:
        m["total"] = m["paid"] + m["open"]
        # whole numbers: no decimal comma in the style attribute
        m["paid_pct"], m["open_pct"] = round(m["paid"] / top * 85), round(m["open"] / top * 85)
    paid = sum(m["paid"] for m in months)
    total = sum(m["total"] for m in months)
    return {"year": year, "months": months, "total": total, "paid": paid, "open": total - paid}


@user_passes_test(is_trainer)
def trainer_groups(request):
    """The weekly training times the trainer is responsible for, as cards (the group page follows later),
    and below them the trial trainings at these times."""
    trainer = request.user.trainer
    sessions = (
        Session.objects.filter(trainer=trainer)
        .select_related("spot")
        .prefetch_related("trainer__user")
        .annotate(participant_count=Count("participants", distinct=True))
        .order_by("day_key", "start_time")
    )
    for session in sessions:
        session.co_trainers = [t.user.first_name for t in session.trainer.all() if t.pk != trainer.pk]
    # Probetraining: the next trial dates at the own training times (as on the trial dashboard), and the
    # groups in progress (not archived) with a date at one of them, e.g. to upload an application after
    # the last date. People and contacts are on the group page.
    own = TrialGroup.objects.filter(trial_dates__session__trainer=trainer).values("pk")
    # pk__in instead of filtering the dates directly, so the card numbers count all dates of the group
    trial_groups = annotate_groups(TrialGroup.objects.filter(pk__in=own, archived__isnull=True)).order_by(*ACTIVE_GROUP_ORDER)
    crumbs = trail(request, "trainer", "Trainingsgruppen", step="gruppen", fixed=True)
    return render(request, "trainer/trainer_groups.html", {
        "sessions": sessions,
        "upcoming": upcoming_trial_dates(request.user, board=False),
        "groups": trial_groups,
        **crumbs,
        "trial_von": f"{crumbs['von_next']}/probetraining",  # for the trial calendar and group cards
    })


@user_passes_test(is_privileged)
def trainer_group_detail(request, pk):
    """A weekly training time as a group: who ticked "Teilnahme" for it, with their contacts.
    Built like the trial group page, without dates, attendance and outcomes. Open to every trainer
    (e.g. a substitute) and the board, like the trial groups."""
    session = get_object_or_404(Session.objects.select_related("spot").prefetch_related("trainer__user"), pk=pk)
    participants = group_participants(session)
    # contact person and emergency number are columns only if a minor here has one of them
    show_parent = any(p.age is not None and p.age < 18 and (p.parent or p.parent_telnr) for p in participants)
    return render(request, "trainer/training_group_detail.html", {
        **group_trail(request, session),
        "object": session,
        "participants": participants,
        "show_parent": show_parent,
        "candidates": group_candidates(session),
        **group_dashboard(session, participants),
    })


def group_participants(session):
    """Everyone on a training time's list (who ticked "Teilnahme"), by name."""
    return list(session.participants.select_related("user").order_by("user__last_name", "user__first_name"))


def iso_week(moment):
    return moment.isocalendar()[:2]


def week_cells(entries, weeks):
    """One heatmap row: per entry 2 = there, 1 = at another training the same week, 0 = not there; and the
    date last there. weeks: {iso week: {entry ids}} of every entry the person attended, any training time."""
    cells, last_seen = [], None
    for entry in entries:
        same_week = weeks.get(iso_week(entry.date), set())
        if entry.pk in same_week:
            cells.append(2)
            last_seen = entry.date
        elif same_week:
            cells.append(1)
        else:
            cells.append(0)
    return cells, last_seen


def group_trail(request, session, current=None):
    """Breadcrumbs of a training group (current: a page below it, e.g. the e-mail form). Without a trail
    (e.g. a bookmark): trainers come from their groups, everyone else from the board."""
    default = "trainer/gruppen" if is_trainer(request.user) else "vorstand"
    step = f"gruppe:{session.pk}"
    if current:
        return trail(request, f"{default}/{step}", current)
    return trail(request, default, session.title, step=step)


def group_dashboard(session, participants):
    """Data for the dashboard below the list, from the trainers' session entries (Trainingsstunden):
    - timeline: participants per entry of this training time (members, guests and trial participants)
    - heatmap: per person on the list and entry: 2 = there, 1 = at another training the same week, 0 = not there
    """
    entries = list(
        TrainingSessionEntry.objects.filter(session=session, date__isnull=False)
        .annotate(count=Count("participant", distinct=True)).prefetch_related("trainer__user", "cotrainer__user").order_by("date")
    )
    # trainers and co-trainers are not participants of an entry but count as people at the training
    for entry in entries:
        entry.trainer_roles = {t.pk: "Co-Trainer*in" for t in entry.cotrainer.all()}
        entry.trainer_roles.update({t.pk: "Trainer*in" for t in entry.trainer.all()})  # trainer wins over co-trainer
        entry.trainer_count = len(entry.trainer_roles)
        entry.total = entry.count + entry.trainer_count
    timeline = [{"date": e.date.strftime("%Y-%m-%d"), "label": e.date.strftime("%d.%m.%Y"),
                 "count": e.total, "trainers": e.trainer_count} for e in entries]
    trainer_rows = trainer_heatmap(session, entries)

    # every recorded attendance of the people on the list, any training time (for the "same week" cells)
    attended = {}  # user id -> {iso week: {entry id}}
    rows = TrainingSessionParticipant.objects.filter(
        user__in=[p.user_id for p in participants], session__date__isnull=False
    ).values_list("user", "session_id", "session__date")
    for user_id, entry_id, day in rows:
        attended.setdefault(user_id, {}).setdefault(iso_week(day), set()).add(entry_id)

    heatmap = []
    for profile in participants:
        cells, last_seen = week_cells(entries, attended.get(profile.user_id, {}))
        heatmap.append({"profile": profile, "cells": list(zip(entries, cells)), "last_seen": last_seen})

    # "Andere": who was there but is not on the list (members to add, guests, trial participants)
    on_list = {p.user_id for p in participants}
    others = {entry.pk: [] for entry in entries}
    for row in TrainingSessionParticipant.objects.filter(session__in=entries).select_related("user").order_by("pk"):
        if row.user_id and row.user_id in on_list:
            continue
        if row.user_id:
            label = f"{row.user.get_full_name()} (Mitglied)"
        elif row.tester_id:
            label = f"{row.name or 'Probetraining'} (Probetraining)"
        elif row.name:
            label = f"{row.name} (Gast)"
        else:
            label = row.display_name  # the member account was deleted
        others[row.session_id].append(label)
    other_cells = [(entry, others[entry.pk]) for entry in entries]
    has_others = any(names for _, names in other_cells)
    return {"entries": entries, "timeline": timeline, "heatmap": heatmap, "other_cells": other_cells, "has_others": has_others,
            "trainer_rows": trainer_rows}


def trainer_heatmap(session, entries):
    """The trainer rows on top of the heatmap: the group's trainers and everyone who trained one of its
    entries (as trainer or co-trainer). Per entry: 2 = trained it, 1 = trained another one that week, 0 = not."""
    people = {t.pk: t for t in session.trainer.select_related("user")}
    for entry in entries:
        for t in list(entry.trainer.all()) + list(entry.cotrainer.all()):
            people.setdefault(t.pk, t)
    if not people:
        return []
    # every entry anywhere they trained, for the "same week" cells
    weeks = {}  # trainer id -> {iso week: {entry id}}
    for through in (TrainingSessionEntry.trainer.through, TrainingSessionEntry.cotrainer.through):
        for trainer_id, entry_id, day in through.objects.filter(
            trainer_id__in=people, trainingsessionentry__date__isnull=False
        ).values_list("trainer_id", "trainingsessionentry_id", "trainingsessionentry__date"):
            weeks.setdefault(trainer_id, {}).setdefault(iso_week(day), set()).add(entry_id)
    in_group = set(session.trainer.values_list("pk", flat=True))
    rows = []
    for trainer in sorted(people.values(), key=lambda t: (t.pk not in in_group, t.user.last_name, t.user.first_name)):
        cells, last_seen = week_cells(entries, weeks.get(trainer.pk, {}))
        cells = [(entry, cell, entry.trainer_roles[trainer.pk] if cell == 2 else "") for entry, cell in zip(entries, cells)]
        rows.append({"trainer": trainer, "cells": cells, "last_seen": last_seen, "in_group": trainer.pk in in_group})
    return rows


def group_candidates(session):
    """Members who were at a training of this training time at least once (recorded in the trainers'
    session entries) but are not on its list, with how often and when they were there last."""
    visits = {
        row["user"]: row
        for row in TrainingSessionParticipant.objects.filter(session__session=session, user__isnull=False)
        .values("user").annotate(count=Count("session", distinct=True), last=Max("session__date"))
    }
    candidates = (
        Profile.objects.filter(user__in=visits, user__is_active=True)
        .exclude(pk__in=session.participants.values("pk"))
        .select_related("user").order_by("user__last_name", "user__first_name")
    )
    for profile in candidates:
        profile.visits = visits[profile.user_id]["count"]
        profile.last_visit = visits[profile.user_id]["last"]
    return candidates


@user_passes_test(is_privileged)
@require_POST
def trainer_group_add(request, pk):
    """Puts someone on a training time's list who was there at least once (see group_candidates)."""
    session = get_object_or_404(Session, pk=pk)
    profile = get_object_or_404(group_candidates(session), pk=request.POST.get("profile") or 0)
    session.participants.add(profile)
    messages.add_message(request, messages.SUCCESS, f"{profile.user.get_full_name()} zu {session.title} hinzugefügt")
    return HttpResponseRedirect(with_von(reverse("trainer_group_detail", args=[session.pk]), group_trail(request, session)["von"]))


@user_passes_test(is_privileged)
@require_POST
def trainer_group_remove(request, pk, profile_pk):
    """Takes someone off a training time's list, e.g. after ticking "Teilnahme" by accident.
    They can tick it again on the dashboard at any time."""
    session = get_object_or_404(Session, pk=pk)
    profile = get_object_or_404(session.participants.select_related("user"), pk=profile_pk)
    session.participants.remove(profile)
    messages.add_message(request, messages.SUCCESS, f"{profile.user.get_full_name()} aus {session.title} entfernt")
    return HttpResponseRedirect(with_von(reverse("trainer_group_detail", args=[session.pk]), group_trail(request, session)["von"]))


@user_passes_test(is_privileged)
@require_POST
def trainer_group_note(request, pk, profile_pk):
    """The trainer notes of someone on the list, edited in place on the group page (saved on leaving the box)."""
    session = get_object_or_404(Session, pk=pk)
    profile = get_object_or_404(session.participants, pk=profile_pk)
    profile.notes_trainer = request.POST.get("value", "").strip()
    profile.save(update_fields=["notes_trainer"])
    return JsonResponse({"success": True})


# the e-mail goes to the whole group, so it opens with this; shown above the message field as well
GROUP_EMAIL_GREETING = "Liebe Trainingsgruppe,"


def group_recipients(session):
    """Everyone on the list with their addresses: the own one and the additional ones (e.g. a parent's)."""
    participants = group_participants(session)
    addresses = user_addresses([p.user for p in participants])
    return [recipient(p.user_id, p.user.get_full_name(), addresses[p.user_id]) for p in participants]


@user_passes_test(is_privileged)
def trainer_group_email(request, pk):
    """Writes to everyone on a training time's list, one e-mail each; the board and the training time's
    trainers get the same e-mail (see mailing.trainer_copies). Participants, board and trainers can be
    left out in the form. Optionally also a notice at the training time. Sending: members/mailing.py."""
    session = get_object_or_404(Session, pk=pk)
    recipients = group_recipients(session)
    info_to, hints = trainer_copies(session.trainer.all())
    reply_to, reply_hints = reply_addresses(request.user)
    crumbs = group_trail(request, session, current="E-Mail an alle")
    form = GroupEmailForm(request.POST or None, recipients=recipients, info_to=info_to)
    reason = (f"Du bekommst diese E-Mail, da du für die Trainingszeit {session.title} ({session.weekday} {session.format_start_time} Uhr)"
              " eingetragen bist. Du kannst dich im Mitgliederbereich von der Trainingszeit abmelden, wenn du keine E-Mails"
              " zu dieser Trainingszeit mehr bekommen möchtest.")
    if request.method == "POST" and form.is_valid():
        text = send_form(request, form, recipients, info_to, reply_to, greeting=GROUP_EMAIL_GREETING, reason=reason)
        if text is None:
            messages.add_message(request, messages.ERROR, "Die E-Mails konnten nicht gesendet werden – bitte später nochmal versuchen.")
        else:
            if form.cleaned_data["notice"]:
                subject, body = form.cleaned_data["subject"], form.cleaned_data["body"]
                notice = Message.objects.create(title=subject, message=body, author=request.user, display="sessions",
                                                autodelete=datetime.now() + timedelta(days=3))
                notice.sessions.add(session)
                text += ", Hinweis bei der Trainingszeit angelegt"
            messages.add_message(request, messages.SUCCESS, text)
            return HttpResponseRedirect(crumbs["back_url"])
    return render(request, "trainer/training_group_email.html", {
        **crumbs, "object": session, "title": "E-Mail an alle",
        **email_page(request, form, recipients, info_to, reply_to, hints + reply_hints, greeting=GROUP_EMAIL_GREETING, reason=reason),
    })


@user_passes_test(is_trainer)
def trainer_data(request):
    trainer = request.user.trainer
    license_days_left = (trainer.license_valid.date() - date.today()).days if trainer.license_valid else None
    documents = [
        ("Vertrag", trainer.contract),
        ("Lizenz", trainer.license),
        ("Ehrenkodex", trainer.codex),
    ]
    return render(request, "trainer/trainer_data.html", {
        **trail(request, "trainer", "Meine Daten", step="daten", fixed=True),
        "trainer": trainer,
        "license_expired": license_days_left is not None and license_days_left < 0,
        "license_expires_soon": license_days_left is not None and 0 <= license_days_left <= 60,
        "documents": documents,
    })

class TrainerListView(LoginRequiredMixin, PrivilegedRequiredMixin, ListView):
    queryset = Trainer.objects.filter(active=True).select_related("user").prefetch_related("qualifications").order_by("user__last_name")
    template_name = "accounts/trainer_list.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(trail(self.request, "vorstand", "Trainerliste", step="trainerliste", fixed=True))
        # deactivated trainers keep their data (see TrainerDeleteView), listed collapsed below
        context["inactive_trainers"] = (
            Trainer.objects.filter(active=False).select_related("user").prefetch_related("qualifications").order_by("user__last_name")
        )
        return context

class TrainerDeleteView(LoginRequiredMixin, BoardRequiredMixin, DeleteView):
    """Deactivates straight from the list, without a confirmation page: it can be undone
    in the "Inaktive Trainer*innen" section below the list."""

    model = Trainer
    http_method_names = ["post"]

    def form_valid(self, form):
        # deactivate instead of delete, see member_role in accounts/views.py
        if conflict := self.object.schedule_conflict():
            messages.add_message(self.request, messages.ERROR, conflict)
        else:
            self.object.active = False
            self.object.save()
            messages.add_message(self.request, messages.SUCCESS, f"{self.object.user.get_full_name()} deaktiviert")
        return HttpResponseRedirect(self.object.get_absolute_url())  # the trainer list

class TrainerUpdateView(LoginRequiredMixin, BoardRequiredMixin, SuccessMessageMixin, UpdateView):
    model = Trainer
    form_class = TrainerForm
    template_name = "trainer/trainer_form.html"
    success_message = "Gespeichert"

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), **trail(self.request, "vorstand/trainerliste", self.object.user.get_full_name(), fixed=True)}


class TrainerSelfUpdateView(LoginRequiredMixin, TrainerRequiredMixin, SuccessMessageMixin, UpdateView):
    form_class = TrainerSelfForm
    template_name = "trainer/trainer_form.html"
    success_url = reverse_lazy("trainer_data")
    success_message = "Gespeichert"
    extra_context = {"is_self": True}

    def get_object(self):
        return self.request.user.trainer

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), **trail(self.request, "trainer/daten", "Bearbeiten", fixed=True)}


class QualificationCreateView(LoginRequiredMixin, BoardRequiredMixin, SuccessMessageMixin, CreateView):
    """The board adds a qualification with its certificate for a trainer (from the trainer list)."""

    form_class = QualificationForm
    template_name = "trainer/qualification_form.html"
    success_url = reverse_lazy("trainer_list")
    success_message = "Weiterbildung hinzugefügt"
    parent_trail = "vorstand/trainerliste"

    def get_trainer(self):
        return get_object_or_404(Trainer, pk=self.kwargs["pk"])

    def form_valid(self, form):
        form.instance.trainer = self.get_trainer()
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        return {
            **super().get_context_data(**kwargs),
            **trail(self.request, self.parent_trail, "Neue Weiterbildung", fixed=True),
            "trainer": self.get_trainer(),
        }


class QualificationSelfCreateView(QualificationCreateView):
    """Trainers add their own, from "Meine Daten"."""

    success_url = reverse_lazy("trainer_data")
    parent_trail = "trainer/daten"

    # replaces the board check of the parent class
    def test_func(self):
        return is_trainer(self.request.user)

    def get_trainer(self):
        return self.request.user.trainer


class QualificationUpdateView(LoginRequiredMixin, BoardRequiredMixin, SuccessMessageMixin, UpdateView):
    """The board edits any qualification; without a new file the certificate stays."""

    model = Qualification
    form_class = QualificationForm
    template_name = "trainer/qualification_form.html"
    success_url = reverse_lazy("trainer_list")
    success_message = "Weiterbildung gespeichert"
    parent_trail = "vorstand/trainerliste"

    def get_context_data(self, **kwargs):
        return {
            **super().get_context_data(**kwargs),
            **trail(self.request, self.parent_trail, "Weiterbildung bearbeiten", fixed=True),
            "trainer": self.object.trainer,
        }


class QualificationSelfUpdateView(QualificationUpdateView):
    """Trainers edit their own, from "Meine Daten"."""

    success_url = reverse_lazy("trainer_data")
    parent_trail = "trainer/daten"

    # replaces the board check of the parent class
    def test_func(self):
        return is_trainer(self.request.user)

    def get_queryset(self):
        return self.request.user.trainer.qualifications.all()  # only their own


class QualificationDeleteView(LoginRequiredMixin, BoardRequiredMixin, SuccessMessageMixin, DeleteView):
    model = Qualification
    http_method_names = ["post"]  # the page asks before sending
    success_url = reverse_lazy("trainer_list")
    success_message = "Weiterbildung gelöscht"


class QualificationSelfDeleteView(LoginRequiredMixin, TrainerRequiredMixin, SuccessMessageMixin, DeleteView):
    http_method_names = ["post"]
    success_url = reverse_lazy("trainer_data")
    success_message = "Weiterbildung gelöscht"

    def get_queryset(self):
        return self.request.user.trainer.qualifications.all()  # only their own
