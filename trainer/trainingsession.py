from django.urls import path
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.http import HttpResponse, JsonResponse
from datetime import datetime
from itertools import groupby
from trainer.forms import TrainingSessionForm, find_duplicate
from trainer.models import month_of
from trainer.models import TrainingSessionEntry, TrainingSessionParticipant, TrainingSessionInvoice
from members.models import Trainer, Profile, Session
from members.breadcrumbs import entry_label, trail, with_von
from members.roles import is_board, is_privileged, is_trainer
from public.trials import expected_testers, session_trial_groups
from django.contrib.auth.decorators import user_passes_test
from django.views.decorators.http import require_POST
from django.db import transaction
from django.db.models import Count, Q
from django.contrib import messages

def entry_default(request):
    """Where a training session entry sits without a trail (e.g. a bookmark): trainers in their tables,
    the board in the list of sessions and invoices."""
    return "trainer/tabellen" if is_trainer(request.user) else "vorstand/rechnungen"


def entry_trail(request, entry, current=None):
    """Breadcrumbs of an entry's page, or (current) of a page below it, e.g. the edit form."""
    step = f"stunde:{entry.pk}"
    if current:
        return trail(request, f"{entry_default(request)}/{step}", current)
    return trail(request, entry_default(request), entry_label(entry), step=step)


def list_trail(request):
    return trail(request, "vorstand", "Trainingsstunden & Rechnungen", step="rechnungen")


@user_passes_test(is_privileged)  # trainers in their table, chairmen on the detail page
@require_POST
def session_delete(request, pk):
    """From the trainer's table (htmx: the row disappears) or the detail page (back to the page it was
    opened from, e.g. the training group after finding a duplicate there)."""
    entry = get_object_or_404(TrainingSessionEntry, pk=pk)
    from_page = not request.headers.get("HX-Request")
    crumbs = entry_trail(request, entry)
    if entry.is_invoiced:
        # deleting it would make the invoice wrong; htmx keeps the row on an error status
        if from_page:
            messages.add_message(request, messages.ERROR, "Diese Stunde ist bereits abgerechnet und kann nicht gelöscht werden.")
            return redirect(with_von(reverse('trainingsession_detail', args=[pk]), crumbs['von']))
        return HttpResponse("Bereits abgerechnet", status=409)
    label = entry_label(entry)
    entry.delete()
    if not from_page:
        return HttpResponse("")
    messages.add_message(request, messages.SUCCESS, f"{label} gelöscht")
    return redirect(crumbs['back_url'])

## HTMX snippets
def snippet_context(request, session):
    """What every list snippet gets: the entry and the list type (?type=member, trainer, ...)."""
    return {'session': session, 'type': request.GET.get('type')}


def trainer_field(session, type):
    """The entry's trainers (type "trainer") or co-trainers (anything else)."""
    return session.trainer if type == 'trainer' else session.cotrainer


@user_passes_test(is_privileged)
def get_participants_list(request, pk):
    """The participants snippet of the detail page: members, trial participants or non-members (?type=)."""
    session = get_object_or_404(TrainingSessionEntry, pk=pk)
    context = snippet_context(request, session)
    type = context['type']

    if type=='member':
        # both by first name, as the chips show the names
        present = list(session.participant.filter(user__isnull=False).select_related('user__profile')
                       .order_by('user__first_name', 'user__last_name'))
        # registered for this training time, not entered yet: quick-select chips
        registered = list(
            session.session.participants.exclude(user__in=[p.user_id for p in present]).select_related('user')
            .order_by('user__first_name', 'user__last_name')
        ) if session.session else []
        context.update({
            'object_list': present,
            'registered': registered,
        })
    elif type=='trial':
        # trial participants: the ones entered, and the ones whose group comes to this training but are not entered yet
        # archived groups are done: their participants aren't shown any more
        entered = list(session.participant.filter(tester__isnull=False).exclude(tester__trial_group__archived__isnull=False)
                       .select_related('tester__trial_group'))
        expected = list(expected_testers(session).exclude(pk__in=[p.tester_id for p in entered]).select_related('trial_group'))
        # one block per trial group registered for this training (see session_trial_groups)
        blocks = {group.pk: {'group': group, 'expected': [], 'entered': []} for group in session_trial_groups(session)}
        for tester in expected:
            blocks[tester.trial_group_id]['expected'].append(tester)
        # entered, but moved to another group (or back to waiting) since then: listed below the blocks
        moved = []
        for participant in entered:
            block = blocks.get(participant.tester.trial_group_id)
            (block['entered'] if block else moved).append(participant)
        context.update({
            'object_list': entered, 'trial_groups': list(blocks.values()), 'moved': moved,
        })
        return render(request, 'trainingsession/snippet_trial_list.html', context)
    else:
        context.update({'object_list':session.participant.filter(user__isnull=True, tester__isnull=True)})
    return render(request,'trainingsession/snippet_participantslist.html',context)

@user_passes_test(is_privileged)
def get_trainer_list(request, pk):
    """The trainers or co-trainers snippet of the detail page (?type=)."""
    session = get_object_or_404(TrainingSessionEntry, pk=pk)
    context = snippet_context(request, session)
    context['object_list'] = trainer_field(session, context['type']).all()
    return render(request,'trainingsession/snippet_trainerlist.html',context)

@user_passes_test(is_privileged)
@require_POST
def remove_trainer(request, pk):
    """Removes a trainer or co-trainer from the entry, then returns the list snippet."""
    session = get_object_or_404(TrainingSessionEntry, pk=pk)
    trainer = get_object_or_404(Trainer, pk=request.POST.get('trainer_pk'))
    trainer_field(session, request.GET.get('type')).remove(trainer)
    return get_trainer_list(request, pk)

@user_passes_test(is_privileged)
@require_POST
def add_trainer(request, pk):
    """Adds a trainer or co-trainer to the entry, then returns the list snippet."""
    session = get_object_or_404(TrainingSessionEntry, pk=pk)
    trainer = get_object_or_404(Trainer, pk=request.POST.get('trainer_pk'))
    trainer_field(session, request.GET.get('type')).add(trainer)
    return get_trainer_list(request, pk)


@user_passes_test(is_privileged)
@require_POST
def add_member(request, pk):
    """Adds a member to the entry, then returns the list snippet."""
    session = get_object_or_404(TrainingSessionEntry, pk=pk)
    member = get_object_or_404(Profile, pk=request.POST.get('member_pk'))

    # once per member, even if the chip is clicked twice
    TrainingSessionParticipant.objects.get_or_create(session=session, user=member.user)

    return get_participants_list(request, pk)

@user_passes_test(is_privileged)
@require_POST
def add_nonmember(request, pk):
    session = get_object_or_404(TrainingSessionEntry, pk=pk)
    name = request.POST.get('name','').strip()

    # create the participant
    TrainingSessionParticipant(
        session = session,
        name = name
    ).save()

    return get_participants_list(request, pk)

@user_passes_test(is_privileged)
@require_POST
def add_trial_participant(request, pk):
    """Enter an expected trial participant; the link to the request shows up in their trial group."""
    session = get_object_or_404(TrainingSessionEntry, pk=pk)
    tester = get_object_or_404(expected_testers(session), pk=request.POST.get('tester_pk'))
    TrainingSessionParticipant.objects.get_or_create(session=session, tester=tester, defaults={'name': str(tester)})
    return get_participants_list(request, pk)


@user_passes_test(is_privileged)
@require_POST
def delete_participant(request, pk):
    """Removes a participant from this entry (only from this one), then returns the list snippet."""
    entry = get_object_or_404(TrainingSessionEntry, pk=pk)
    get_object_or_404(entry.participant, pk=request.POST.get('part_pk') or 0).delete()
    return get_participants_list(request, pk)

@user_passes_test(is_privileged)
def search(request, pk):
    """Search results for adding a member, trainer or co-trainer (?type=), by the first word of the query."""
    session = get_object_or_404(TrainingSessionEntry, pk=pk)
    context = snippet_context(request, session)
    type = context['type']
    words = request.GET.get("query", "").split()
    query = words[0] if words else None  # the first word only
    name_matches = Q(user__first_name__icontains=query) | Q(user__last_name__icontains=query)
    if query and type == 'member':
        results = Profile.objects.filter(name_matches)
    elif query and type in ['trainer', 'cotrainer']:
        results = Trainer.objects.filter(active=True).filter(name_matches)
    else:
        results = []

    context.update({'object_list':results})
    
    return render(request, 'trainingsession/snippet_searchresult.html', context)

# to populate the session form fields
def billed_hours(start, end):
    """Times for the entry (and so the invoice): the start rounded down, the end rounded up to the
    full hour, so e.g. a 17:15–18:45 training is entered as 17:00–19:00."""
    end_hour = end.hour + (1 if end.minute or end.second else 0)
    # "24:00" is no value for the time field: a training ending after 23:00 keeps its end
    return f"{start.hour:02d}:00", end.strftime("%H:%M") if end_hour >= 24 else f"{end_hour:02d}:00"


def fill_session_details(request):
    """Fills the entry form after choosing the training time (rounded times, see billed_hours)."""
    session = get_object_or_404(Session, pk=request.GET.get("session_id") or None)
    start, end = billed_hours(session.start_time, session.end_time)
    return JsonResponse({
        "start_time": start,
        "end_time": end,
        "group": session.billing_label,
    })

# This is the detail-view
@user_passes_test(is_privileged)
def session_detail_view(request, pk):
    object = get_object_or_404(TrainingSessionEntry, pk=pk)

    if request.method == 'POST':
        notes = request.POST.get('comment','')
        billable = request.POST.get('confirm','off')=='on'

        object.notes = notes
        object.billed = billable
        object.save()
        messages.add_message(request, messages.SUCCESS, "Gespeichert")
        # redirect, so reloading the page does not send the form again
        return redirect(with_von(reverse('trainingsession_detail', args=[object.pk]), entry_trail(request, object)['von']))

    # the board can move billed entries to another training time (see session_relink)
    relink_sessions = Session.objects.order_by("day_key", "start_time") if is_board(request.user) and object.is_invoiced else None
    return render(request, 'trainingsession/detail.html', {
        'object': object, 'relink_sessions': relink_sessions, **entry_trail(request, object),
        # links in the header: the training group and the trial groups that come to this training
        'trial_groups': session_trial_groups(object),
    })

def session_form_values(form):
    """Field values for the hand-written form inputs: the submitted data, or the entry being edited."""
    if form.is_bound:
        return form.data
    entry = form.instance
    if entry.pk is None:
        return {"date": datetime.today().strftime("%Y-%m-%d"), "start": "17:00", "end": "19:00"}
    return {
        "date": entry.date.strftime("%Y-%m-%d") if entry.date else "",
        "session": str(entry.session_id or ""),
        "group": entry.group or "",
        "start": entry.start or "",
        "end": entry.end or "",
    }


def session_form_context(form):
    # min_date limits the date picker; the form itself enforces the limit
    min_date = None if form.allow_old_dates else form.min_date().strftime("%Y-%m-%d")
    return {"form": form, "values": session_form_values(form), "min_date": min_date}


@user_passes_test(is_privileged)
def session_create_view(request):
    form = TrainingSessionForm(request.POST or None, allow_old_dates=is_board(request.user))
    crumbs = trail(request, entry_default(request), "Neue Trainingsstunde")
    # the new (or already existing) entry sits where this form was opened from
    detail = lambda entry: redirect(with_von(reverse('trainingsession_detail', args=[entry.pk]), crumbs['von']))
    if request.method == "POST" and form.is_valid():
        existing = form.duplicate()
        if existing:
            # no second entry for the same training: off to the one that is there
            names = ", ".join(t.user.first_name for t in existing.trainer.all()) or "jemand"
            messages.add_message(request, messages.WARNING,
                f"Diese Trainingsstunde ist schon eingetragen ({existing.date:%d.%m.%Y}, {existing.start}–{existing.end} Uhr, von {names}). Du bist jetzt bei diesem Eintrag.")
            return detail(existing)
        session = form.save()
        # chairmen who aren't trainers add the trainers on the detail page
        if is_trainer(request.user):
            session.trainer.add(request.user.trainer)
        return detail(session)
    return render(request, "trainingsession/index.html", {**session_form_context(form), **crumbs, "sibling_von": crumbs['von']})


@user_passes_test(is_privileged)
def session_edit_view(request, pk):
    entry = get_object_or_404(TrainingSessionEntry, pk=pk)
    crumbs = entry_trail(request, entry, current="Bearbeiten")
    if entry.is_invoiced:
        messages.add_message(request, messages.WARNING, "Diese Stunde ist bereits abgerechnet und kann nicht mehr geändert werden.")
        return redirect(crumbs['back_url'])
    form = TrainingSessionForm(request.POST or None, instance=entry, allow_old_dates=is_board(request.user))
    duplicate = None
    if request.method == "POST" and form.is_valid():
        duplicate = form.duplicate()
        if not duplicate:
            form.save()
            messages.add_message(request, messages.SUCCESS, "Gespeichert")
            return redirect(crumbs['back_url'])
        form.add_error(None, f"Für diese Trainingszeit gibt es am {duplicate.date:%d.%m.%Y} schon eine Trainingsstunde ({duplicate.start}–{duplicate.end} Uhr).")
    # the duplicate sits next to this entry: its trail without this entry
    sibling_von = crumbs['von'].removesuffix(f"/stunde:{entry.pk}")
    return render(request, "trainingsession/index.html", {
        **session_form_context(form), **crumbs, "entry": entry, "duplicate": duplicate, "sibling_von": sibling_von,
    })


@user_passes_test(is_board)
@require_POST
def session_relink(request, pk):
    """The board moves an entry to another training time, also when it is billed already: only the
    link changes (group view, dashboard); date, times and the group name on the invoice stay."""
    entry = get_object_or_404(TrainingSessionEntry, pk=pk)
    target = get_object_or_404(Session, pk=request.POST["session"]) if request.POST.get("session") else None
    entry.session = target
    entry.save(update_fields=["session"])
    text = f"Verknüpft mit {target.title} ({target.weekday} {target.format_start_time} Uhr)" if target else "Keine Trainingszeit mehr verknüpft"
    messages.add_message(request, messages.SUCCESS, text)
    if target and entry.date and entry.date.isoweekday() != target.day_key:
        messages.add_message(request, messages.WARNING, f"Hinweis: Der {entry.date:%d.%m.%Y} ist kein {target.weekday[:-1]}.")
    duplicate = find_duplicate(entry.date, target, entry.group, entry.start, entry.end, exclude=entry.pk)
    if duplicate:
        messages.add_message(request, messages.WARNING, f"Bei {target.title if target else entry.group} gibt es am {duplicate.date:%d.%m.%Y} schon eine Trainingsstunde ({duplicate.start}–{duplicate.end} Uhr).")
    return redirect(with_von(reverse('trainingsession_detail', args=[pk]), entry_trail(request, entry)['von']))


@user_passes_test(is_privileged)
def session_list_view(request):
    from django.db.models.functions import ExtractYear

    year = request.GET.get('year', datetime.today().strftime('%Y'))
    all_years = (
        TrainingSessionEntry.objects
        .filter(date__isnull=False)
        .annotate(year=ExtractYear('date'))
        .values_list('year', flat=True)
        .distinct()
        .order_by('year')
    )

    # the billed sessions of the year as a table: one row per trainer, one cell per month
    sessions = TrainingSessionEntry.objects.filter(billed=True, date__year=int(year)).order_by('date')
    months = sorted({month_of(session.date) for session in sessions})
    cells = {}  # trainer -> {month: [sessions]}
    for session in sessions:
        for trainer in session.get_trainers:
            cells.setdefault(trainer, {}).setdefault(month_of(session.date), []).append(session)
    rows = [(trainer, [cells[trainer].get(month, []) for month in months])
            for trainer in sorted(cells, key=lambda t: (t.user.first_name, t.user.last_name, t.pk))]

    invoices = TrainingSessionInvoice.objects.select_related("trainer__user").annotate(session_count=Count("sessions"))
    unpayed_invoices = invoices.filter(date_payed__isnull=True).order_by('-date_billed')
    # the archive is grouped by the month an invoice was paid (default) or billed, newest first
    archive_by = 'rechnung' if request.GET.get('archiv') == 'rechnung' else 'bezahlt'
    if archive_by == 'bezahlt':
        archive_date, order = (lambda inv: inv.date_payed), '-date_payed'
    else:
        archive_date, order = (lambda inv: inv.date_billed or inv.date_payed), '-date_billed'
    payed_invoices = invoices.filter(date_payed__isnull=False).order_by(order)
    archive = []
    for month, group in groupby(payed_invoices, key=lambda inv: month_of(archive_date(inv))):
        group = list(group)
        archive.append({
            'month': month,
            'invoices': group,
            'total': sum(inv.total_money or 0 for inv in group),
        })

    return render(request, "trainingsession/list.html", {
            **list_trail(request),
            'months':months,
            'rows':rows,
            'unpayed_invoices':unpayed_invoices,
            'archive':archive,
            'archive_by':archive_by,
            'all_years':all_years,
            'year':int(year),
        }
    )

    
def hourly_rate(trainer):
    """The trainer's TAE per hour, None if not set."""
    return float(trainer.salary) if trainer.salary and trainer.salary > 0 else None


def session_hours(session):
    """Duration of a session entry in hours, None if start or end is not HH:MM."""
    try:
        start = datetime.strptime(session.start, "%H:%M")
        end = datetime.strptime(session.end, "%H:%M")
    except (TypeError, ValueError):
        return None
    return (end - start).total_seconds() / 3600


@user_passes_test(is_board)  # the button is board-only too
@require_POST
def generate_invoices(request):
    """One invoice per trainer for all billed sessions that have no invoice yet.

    Trainers with missing data are skipped; their sessions stay open for the next run.
    """
    sessions = list(
        TrainingSessionEntry.objects.filter(invoice__isnull=True, billed=True).prefetch_related("trainer", "cotrainer")
    )
    trainers = sorted(set().union(*(x.get_trainers for x in sessions)), key=lambda t: (t.user.last_name, t.user.first_name))
    date_billed = datetime.today()
    created, skipped = [], []

    for trainer in trainers:
        name = f"{trainer.user.first_name} {trainer.user.last_name}"
        open_sessions = [x for x in sessions if trainer in x.get_trainers]
        rate = hourly_rate(trainer)
        hours = [session_hours(x) for x in open_sessions]
        if rate is None:
            skipped.append(f"{name} (kein TAE-Satz)")
            continue
        if None in hours:
            skipped.append(f"{name} (ungültige Uhrzeit in einer Trainingsstunde)")
            continue

        total_time = sum(hours)
        with transaction.atomic():
            invoice = TrainingSessionInvoice.objects.create(
                date_billed=date_billed,
                trainer=trainer,
                total_time=total_time,
                total_money=round(total_time * rate, 2),
            )
            invoice.sessions.add(*open_sessions)
            invoice.generate_pdf()
        created.append(name)

    if skipped:
        text = f"{len(created)} Abrechnung(en) erstellt. Nicht abgerechnet, bitte Daten ergänzen: {', '.join(skipped)}"
        messages.add_message(request, messages.WARNING, text)
    elif created:
        messages.add_message(request, messages.SUCCESS, f"{len(created)} Abrechnung(en) erstellt.")
    else:
        messages.add_message(request, messages.INFO, "Keine offenen Trainingsstunden zum Abrechnen.")
    return redirect(with_von(reverse('trainingsession_list'), list_trail(request)['von']))


@user_passes_test(is_board)
@require_POST
def mark_invoice_as_payed(request, pk):
    invoice = get_object_or_404(TrainingSessionInvoice, pk=pk)
    invoice.date_payed = datetime.today()
    invoice.save()
    messages.add_message(request, messages.SUCCESS, "Rechnung als bezahlt markiert")
    return redirect(with_von(reverse('trainingsession_list'), list_trail(request)['von']))


@user_passes_test(is_board)
@require_POST
def delete_invoice(request, pk):
    """Deletes an unpaid invoice; its sessions are open again for the next run."""
    invoice = get_object_or_404(TrainingSessionInvoice, pk=pk, date_payed__isnull=True)
    invoice.invoice_pdf.delete(save=False)
    invoice.delete()
    messages.add_message(request, messages.SUCCESS, "Rechnung gelöscht, die Trainingsstunden sind wieder offen")
    return redirect(with_von(reverse('trainingsession_list'), list_trail(request)['von']))


urlpatterns = [
    path("", session_create_view, name="trainingsession_create"),
    path("list", session_list_view, name="trainingsession_list"),
    path("generate-invoices", generate_invoices, name="generate_invoices"),
    path("<int:pk>", session_detail_view, name="trainingsession_detail"),
    path("<int:pk>/bearbeiten/", session_edit_view, name="trainingsession_edit"),
    path("<int:pk>/remove/", session_delete, name='trainingsession_delete'),
    path("<int:pk>/trainingszeit/", session_relink, name='trainingsession_relink'),
    path("<int:pk>/set-payed/", mark_invoice_as_payed, name='trainingsession_mark_invoice_as_payed'),
    path("rechnung/<int:pk>/loeschen/", delete_invoice, name='trainingsession_delete_invoice'),
    path("<int:pk>/search", search, name="trainingsession_search"),
    path("<int:pk>/trainer/list", get_trainer_list, name='trainingsession_get_trainerlist'),
    path("<int:pk>/trainer/add", add_trainer, name='trainingsession_add_trainer'),
    path("<int:pk>/trainer/remove", remove_trainer, name='trainingsession_del_trainer'),
    path("<int:pk>/participant/list", get_participants_list, name='trainingsession_get_participants'),
    path("<int:pk>/participant/add", add_member, name='trainingsession_add_member'),
    path("<int:pk>/participant/remove/", delete_participant, name='trainingsession_del_participant'),
    path("<int:pk>/participant/non-member/", add_nonmember, name="trainingsession_nonmember_add"),
    path("<int:pk>/participant/trial/", add_trial_participant, name="trainingsession_trial_add"),
    path("ajax/session-details/", fill_session_details, name="fill_session_details")
]

