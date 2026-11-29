"""Trial groups: who is expected when, and who actually came.

Attendance is not stored separately: it comes from the training session entries the
trainers fill in. A trial participant counts as present on a trial date when they are
a participant (linked via TrainingSessionParticipant.tester) of an entry for that
training time on that day.

Archived groups are done: their participants are anonymised and left out of every list
and count, except the overview of archived groups and the group page itself.
"""
import logging
from datetime import date, datetime, timedelta
from io import BytesIO

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import Count, F, Max, Min, Q
from PIL import Image, ImageOps

from members.models import Profile
from trainer.models import TrainingSessionEntry, TrainingSessionParticipant

from .models import Tester, TrialDate, TrialGroup

# a group can be archived once everyone in it has one of these outcomes
FINAL_OUTCOMES = ["member", "declined"]

logger = logging.getLogger(__name__)

# photos of paper forms (consent, membership application) taken by trainers; shrunk in the browser
# (static/photo_upload.js), so this only stops files that are no photos at all
PHOTO_MAX_BYTES = 15 * 1024 * 1024


def is_photo(upload):
    return (upload.content_type or "").startswith("image/") and upload.size <= PHOTO_MAX_BYTES


A4_WIDTH_INCH = 8.27


def photos_to_pdf(photos):
    """One PDF page per photo, in order; the resolution makes the widest page about A4 wide."""
    images = [ImageOps.exif_transpose(Image.open(photo)).convert("RGB") for photo in photos]
    pdf = BytesIO()
    images[0].save(
        pdf, "PDF", save_all=True, append_images=images[1:],
        resolution=max(image.width for image in images) / A4_WIDTH_INCH,
    )
    return pdf.getvalue()


def email_board(subject, body, filename=None, photos=()):
    """Mail to the board (TO_EMAIL); the photos go in as one PDF <filename>.pdf, built in memory, never stored.

    If a photo cannot be read as an image, the files are attached as they are instead.
    Returns False if sending failed (logged), so the caller can ask the trainer to hand in the paper.
    """
    email = EmailMessage(subject, body, to=[settings.TO_EMAIL])
    if photos:
        try:
            email.attach(f"{filename}.pdf", photos_to_pdf(photos), "application/pdf")
        except Exception:
            logger.exception("PDF from photos failed, attaching the photos: %s", subject)
            for number, photo in enumerate(photos, 1):
                photo.seek(0)
                email.attach(f"{filename}-{number}.jpg", photo.read(), photo.content_type)
    try:
        email.send()
        return True
    except Exception:
        logger.exception("email to the board failed: %s", subject)
        return False


def annotate_groups(groups):
    """Numbers for the group cards (dashboard, trainer document): size, outcomes, dates done, first and last date."""
    return groups.annotate(
        size=Count("testers", distinct=True),
        decided_count=Count("testers", filter=~Q(testers__outcome=""), distinct=True),
        applied_count=Count("testers", filter=Q(testers__outcome="applied"), distinct=True),
        member_count=Count("testers", filter=Q(testers__outcome="member"), distinct=True),
        declined_count=Count("testers", filter=Q(testers__outcome="declined"), distinct=True),
        date_count=Count("trial_dates", distinct=True),
        past_count=Count("trial_dates", filter=Q(trial_dates__date__lt=date.today()), distinct=True),
        first_date=Min("trial_dates__date"),
        last_date=Max("trial_dates__date"),
    )


# running and upcoming groups first, finished ones last; groups without dates yet are new, so on top
ACTIVE_GROUP_ORDER = [F("last_date").desc(nulls_first=True), "-created"]


def current_testers():
    """Trial requests that are not in an archived group."""
    return Tester.objects.filter(trial_group__archived__isnull=True)


def weekday_matches(trial_date):
    """The date falls on the weekday of its training time (Session.day_key: Mo = 1)."""
    return trial_date.session.day_key - 1 == trial_date.date.weekday()


# not a member yet and not decided against it: may keep coming to the training after the trial dates
OPEN_OUTCOMES = ("", "applied")


def expected_testers(entry):
    """Trial participants for this training session entry: everyone whose group has a trial date on
    that day, and, from the current groups with trial dates at this training time on other days,
    those who aren't members yet (e.g. still coming while the membership is being processed)."""
    if not entry.session_id or not entry.date:
        return Tester.objects.none()
    at_session = Q(trial_group__trial_dates__session=entry.session_id)
    on_date = at_session & Q(trial_group__trial_dates__date=entry.date.date())
    return current_testers().filter(on_date | (at_session & Q(outcome__in=OPEN_OUTCOMES))).distinct().order_by("first_name", "last_name")


def session_trial_groups(entry):
    """The trial groups registered for this entry's training time, those with a trial date on that day
    first, then the ones with trial dates on other days that still have someone who isn't a member yet.
    Archived groups are done: never listed. Each with .on_date."""
    if not entry.session_id or not entry.date:
        return []
    current = TrialGroup.objects.filter(archived__isnull=True, trial_dates__session=entry.session_id)
    on_date = set(current.filter(trial_dates__date=entry.date.date()).values_list("pk", flat=True))
    still_open = set(current.filter(testers__outcome__in=OPEN_OUTCOMES).values_list("pk", flat=True))
    groups = list(TrialGroup.objects.filter(pk__in=on_date | still_open))
    for group in groups:
        group.on_date = group.pk in on_date
    return sorted(groups, key=lambda g: (not g.on_date, g.name))


def group_attendance(group):
    """Rows for the attendance table of a group.

    Returns (dates, rows): rows are (tester, [status per date]) with status True (came),
    False (an entry exists for that date, but without them) or None (no entry yet). Each tester also
    gets .extra_visits: the trainings they came to on other days.
    """
    dates = list(group.trial_dates.select_related("session"))
    testers = list(group.testers.order_by("last_name", "first_name"))
    entries = {
        d.pk: [e.pk for e in TrainingSessionEntry.objects.filter(session=d.session_id, date__date=d.date).order_by("pk")]
        for d in dates
    }
    for d in dates:
        d.entry_pk = entries[d.pk][0] if entries[d.pk] else None  # the training session entered for this date
    present = set(
        TrainingSessionParticipant.objects.filter(tester__in=testers, session__in=[pk for pks in entries.values() for pk in pks])
        .values_list("tester_id", "session_id")
    )
    # visits on other days than the trial dates (e.g. still coming while the membership is processed):
    # tester.extra_visits, the training session entries by date
    trial_entries = [pk for pks in entries.values() for pk in pks]
    extra = {}
    for participant in (TrainingSessionParticipant.objects.filter(tester__in=testers).exclude(session__in=trial_entries)
                        .select_related("session__session").order_by("session__date")):
        extra.setdefault(participant.tester_id, []).append(participant.session)
    rows = []
    for tester in testers:
        tester.extra_visits = extra.get(tester.pk, [])
        statuses = []
        for d in dates:
            if not entries[d.pk]:
                statuses.append(None)
            else:
                statuses.append(any((tester.pk, entry) in present for entry in entries[d.pk]))
        rows.append((tester, statuses))
    return dates, rows


def attended_trainings(tester):
    """Every training the person was entered in as trial participant, independent of their (current) group."""
    return (
        TrainingSessionParticipant.objects.filter(tester=tester)
        .select_related("session__session")
        .order_by("session__date")
    )


def upcoming_trial_dates(user, board):
    """Trial dates from today on: all of them for the board, a trainer only sees their own training times."""
    dates = TrialDate.objects.filter(date__gte=date.today(), group__archived__isnull=True).select_related("group", "session").prefetch_related("group__testers")
    if not board:
        trainer = getattr(user, "trainer", None)
        dates = dates.filter(session__trainer=trainer) if trainer else dates.none()
    return dates.distinct()


def finished_testers():
    """Everyone in a group whose trial dates are all over, with .visits; the ones without outcome first."""
    finished = (
        TrialGroup.objects.filter(trial_dates__isnull=False, archived__isnull=True)
        .exclude(trial_dates__date__gte=date.today())
    )
    return (
        Tester.objects.filter(trial_group__in=finished)
        .annotate(visits=Count("attendances"))
        .select_related("trial_group")
        .order_by("outcome", "last_name", "first_name")  # empty (open) sorts first
    )


def mark_member(first_name, last_name, birthday):
    """Trial requests of someone who is a member now (same name and birthday) get the outcome "Mitglied"."""
    if not (first_name and last_name and birthday):
        return
    if isinstance(birthday, datetime):  # Profile.birthday is a datetime, but forms set a plain date
        birthday = birthday.date()
    current_testers().filter(
        first_name__iexact=first_name.strip(), last_name__iexact=last_name.strip(), birthday__date=birthday
    ).exclude(outcome="member").update(outcome="member")


def can_archive(group):
    """Not archived yet, has participants, and every one of them became a member or decided against it."""
    testers = group.testers.all()
    return group.archived is None and testers.exists() and not testers.exclude(outcome__in=FINAL_OUTCOMES).exists()


def find_member(tester):
    """The member account of a trial participant (same name and birthday), if there is one."""
    profile = Profile.objects.filter(
        user__first_name__iexact=tester.first_name.strip(),
        user__last_name__iexact=tester.last_name.strip(),
        birthday__date=tester.birthday.date(),
    ).select_related("user").first()
    return profile.user if profile else None


@transaction.atomic
def archive_group(group):
    """Archives a finished group and removes its participants' personal data.

    Every request keeps its group, outcome, gender and year of birth (birthday: 1 January),
    the rest is replaced by "Archiviert <n>" or emptied. Their entries in the training sessions
    lose name and notes the same way, except for members: that attendance moves to their
    member account, so it still counts as their participation.
    """
    for number, tester in enumerate(group.testers.order_by("pk"), start=1):
        member = find_member(tester) if tester.outcome == "member" else None
        if member:
            for participant in TrainingSessionParticipant.objects.filter(tester=tester):
                if participant.session.participant.filter(user=member).exists():
                    participant.delete()  # already entered as member in that training
                else:
                    participant.user, participant.tester, participant.name = member, None, None
                    participant.save()
        tester.first_name, tester.last_name = "Archiviert", str(number)
        tester.email, tester.telnr, tester.contact_person = "", None, ""
        tester.notes, tester.board_notes, tester.has_consent = None, "", False
        tester.birthday = tester.birthday.replace(month=1, day=1)
        tester.save()
        TrainingSessionParticipant.objects.filter(tester=tester).update(name=str(tester), notes=None)
    group.archived = date.today()
    group.save(update_fields=["archived"])


# requests that never got a trial group are deleted after this long (promised in the data protection statement)
STALE_REQUEST_AGE = timedelta(days=365)


def delete_stale_requests():
    """Deletes requests that waited longer than STALE_REQUEST_AGE without a group.

    Requests from before the request date was stored (created is empty) are left alone: their age is unknown.
    """
    Tester.objects.filter(trial_group__isnull=True, created__lt=datetime.now() - STALE_REQUEST_AGE).delete()
