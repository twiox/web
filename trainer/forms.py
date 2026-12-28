from datetime import date, timedelta
from django import forms
from members.mailing import EmailForm
from members.models import Qualification, Trainer
from accounts.forms import MdcFormMixin, date_widget
from .models import TrainingSessionEntry

def minutes(value):
    """ "17:30" -> 1050; None for an empty or odd time (the times are free text fields)."""
    try:
        hours, mins = str(value).strip().split(":")[:2]
        return int(hours) * 60 + int(mins)
    except (ValueError, AttributeError):
        return None


WEEKDAY_NAMES = {1: "Montag", 2: "Dienstag", 3: "Mittwoch", 4: "Donnerstag", 5: "Freitag", 6: "Samstag", 7: "Sonntag"}


def find_duplicate(day, session, group, start, end, exclude=None):
    """An existing entry for the same training on the same day with overlapping times, or None.
    Same training: the same training time, or without one the same group name."""
    if not day:
        return None
    candidates = TrainingSessionEntry.objects.filter(date__date=day.date()).exclude(pk=exclude)
    group = (group or "").strip()
    if session:
        candidates = candidates.filter(session=session)
    elif group:
        candidates = candidates.filter(session__isnull=True, group__iexact=group)
    else:
        return None
    start, end = minutes(start), minutes(end)
    for entry in candidates.order_by("pk"):
        other_start, other_end = minutes(entry.start), minutes(entry.end)
        # without complete times, the same training on the same day counts as the same entry
        if None in (start, end, other_start, other_end) or (start < other_end and other_start < end):
            return entry
    return None


class TrainingSessionForm(forms.ModelForm):
    # trainers may only enter sessions up to this far back; chairmen may enter any date
    MAX_AGE = timedelta(weeks=4)

    # shown after a weekday mismatch: the training really was on another day this time
    other_day = forms.BooleanField(required=False)

    def __init__(self, *args, allow_old_dates=False, **kwargs):
        super().__init__(*args, **kwargs)
        # optional in the model (old entries), but every new or edited entry needs one: invoices, the
        # duplicate check and the group dashboards all go by the date
        self.fields["date"].required = True
        self.allow_old_dates = allow_old_dates
        self.weekday_mismatch = False

    @classmethod
    def min_date(cls):
        return date.today() - cls.MAX_AGE

    def clean_date(self):
        value = self.cleaned_data["date"]
        # an unchanged date stays editable, so trainers can still fix e.g. the group of an older entry
        date_set = self.instance.pk is None or "date" in self.changed_data
        if value and date_set and not self.allow_old_dates and value.date() < self.min_date():
            raise forms.ValidationError(
                "Einheiten, die länger als 4 Wochen zurückliegen, kann nur der Vorstand eintragen."
            )
        return value

    def duplicate(self):
        """An existing entry for the same training on the same day with overlapping times, or None."""
        data = self.cleaned_data
        return find_duplicate(data.get("date"), data.get("session"), data.get("group"),
                              data.get("start"), data.get("end"), exclude=self.instance.pk)

    def clean(self):
        cleaned_data = super().clean()
        day, session = cleaned_data.get("date"), cleaned_data.get("session")
        # the date must fall on the training time's weekday; checked when one of them is set or changed,
        # so older entries stay editable; real exceptions (e.g. moved for a holiday) are confirmed
        changed = self.instance.pk is None or {"date", "session"} & set(self.changed_data)
        if day and session and changed and not cleaned_data.get("other_day") and day.isoweekday() != session.day_key:
            self.weekday_mismatch = True
            self.add_error("date", f"Der {day:%d.%m.%Y} ist ein {WEEKDAY_NAMES[day.isoweekday()]}, "
                                   f"die Trainingszeit {session.title} ist {session.weekday.lower()}.")
        return cleaned_data

    class Meta:
        model = TrainingSessionEntry
        fields = [
            'date',
            'session',
            'group',
            'start',
            'end',
        ]  # notes are edited on the detail page


class TrainerForm(MdcFormMixin, forms.ModelForm):
    """Edited by the board; trainers use TrainerSelfForm, which has no TAE rate."""

    license_valid = forms.DateField(label="Lizenz gültig bis", required=False, widget=date_widget())
    trainer_email = forms.EmailField(label="Öffentliche E-Mail-Adresse", required=False, empty_value=None)

    class Meta:
        model = Trainer
        fields = [
            "trainer_telnr", "trainer_email",
            "license_level", "license_number", "license_valid", "salary",
            "image", "contract", "license", "codex",
        ]
        labels = {
            "trainer_telnr": "Öffentliche Telefonnummer",
            "license_level": "Lizenzstufe",
            "license_number": "Lizenznummer",
            "salary": "TAE pro Stunde (€)",
            "image": "Profilbild",
            "contract": "Vertrag",
            "license": "Lizenz",
            "codex": "Ehrenkodex",
        }
        widgets = {
            # plain file inputs: no "currently / clear" text, the template shows the current file
            "image": forms.FileInput, "contract": forms.FileInput,
            "license": forms.FileInput, "codex": forms.FileInput,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.FileInput):
                field.widget.attrs.pop("class", None)

    @property
    def file_fields(self):
        return [self[name] for name in ["image", "contract", "license", "codex"]]


class TrainerSelfForm(TrainerForm):
    class Meta(TrainerForm.Meta):
        fields = [name for name in TrainerForm.Meta.fields if name != "salary"]


CERTIFICATE_MAX_MB = 10


class QualificationForm(MdcFormMixin, forms.ModelForm):
    """A training event with its certificate; the view sets the trainer."""

    class Meta:
        model = Qualification
        fields = ["name", "date", "credits", "certificate"]
        widgets = {"date": date_widget(), "certificate": forms.FileInput}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["credits"].widget.attrs["min"] = 0
        self.fields["certificate"].widget.attrs.pop("class", None)

    def clean_certificate(self):
        # the media folder is served from our domain, so look into the file and not only at its name
        certificate = self.cleaned_data["certificate"]
        if "certificate" not in self.changed_data:
            return certificate  # editing: the stored file stays
        if certificate.size > CERTIFICATE_MAX_MB * 1024 * 1024:
            raise forms.ValidationError(f"Die Datei ist größer als {CERTIFICATE_MAX_MB} MB.")
        is_pdf = certificate.read(5) == b"%PDF-"
        certificate.seek(0)
        if not is_pdf:
            raise forms.ValidationError("Die Datei ist kein gültiges PDF.")
        return certificate


class GroupEmailForm(EmailForm):
    """E-mail from the group page to everyone on a training time's list, optionally also as a notice there."""

    notice = forms.BooleanField(label="Auch als Hinweis bei dieser Trainingszeit anzeigen (3 Tage)", required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["notice"].widget.attrs.pop("class", None)  # rendered as a chip
