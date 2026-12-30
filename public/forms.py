from django import forms
from accounts.forms import MdcFormMixin, date_widget
from members.forms import EventContentMixin, limit_projects
from members.models import calculate_age
from members.models import Session
from trainer.models import TrainingSessionParticipant
from .models import PublicEvent, Teamer, Tester, TrialDate, TrialGroup

# the choices of the trial sign-up form on the interested page
SEX_CHOICES = [("weiblich", "weiblich"), ("männlich", "männlich"), ("divers", "divers"), ("keine Angabe", "keine Angabe")]


class CaptchaField(forms.CharField):
    """Against spam bots: the visitor types in the word shown next to the field."""

    def validate(self, value):
        super().validate(value)
        if value.lower() != "parkour":  # phones start with a capital letter
            raise forms.ValidationError("Bitte gib hier das Wort „parkour“ ein.")


def minor_needs_contact(form, cleaned_data):
    """Minors are usually signed up by a parent; we need to know who to talk to."""
    birthday, contact = cleaned_data.get("birthday"), cleaned_data.get("contact_person")
    if birthday and calculate_age(birthday) < 18 and not contact:
        form.add_error("contact_person", "Bei Minderjährigen bitte eine Kontaktperson (z.B. ein Elternteil) angeben.")


class ProbetrainingForm(forms.ModelForm):
    """Public trial request on the interested page."""

    confirm = forms.BooleanField()
    captcha = CaptchaField()

    class Meta:
        model = Tester
        fields = [
            "first_name",
            "last_name",
            "birthday",
            "contact_person",
            "email",
            "telnr",
            "notes",
            "confirm",
            "sex",
        ]

    def clean(self):
        cleaned_data = super().clean()
        minor_needs_contact(self, cleaned_data)
        return cleaned_data


class TesterForm(MdcFormMixin, forms.ModelForm):
    """Trainers and chairmen correct a trial participant's data."""

    birthday = forms.DateTimeField(label="Geburtsdatum", widget=date_widget())
    sex = forms.ChoiceField(label="Geschlecht", choices=SEX_CHOICES)

    class Meta:
        model = Tester
        fields = [
            "first_name", "last_name", "birthday", "sex", "contact_person", "email", "telnr", "notes", "has_consent",
            "trial_group", "board_notes",
        ]
        labels = {"email": "E-Mail", "notes": "Notizen", "contact_person": "Kontaktperson (bei Minderjährigen)"}
        widgets = {"notes": forms.Textarea, "board_notes": forms.Textarea}

    def __init__(self, *args, board=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["notes"].widget.attrs["rows"] = 4
        # archived groups are closed (the edit page only opens testers outside them)
        self.fields["trial_group"].queryset = TrialGroup.objects.filter(archived__isnull=True).order_by("name")
        self.fields["trial_group"].empty_label = "– wartet –"
        if board:
            self.fields["board_notes"].widget.attrs["rows"] = 4
        else:
            del self.fields["board_notes"]  # written by the board, the trainers only read them
        self.fields["has_consent"].widget.attrs.pop("class", None)  # rendered as a chip
        if self.instance.age is not None and self.instance.age >= 18:
            del self.fields["has_consent"]  # only minors need their parents' consent


class TeamerForm(MdcFormMixin, forms.ModelForm):
    """A person on the public team page ("Das Team")."""

    public_email = forms.EmailField(label="Öffentliche E-Mail-Adresse", required=False, empty_value=None)

    class Meta:
        model = Teamer
        fields = ["name", "position", "priority", "public_telnr", "public_email", "notes", "picture"]
        labels = {
            "priority": "Reihenfolge",
            "public_telnr": "Öffentliche Telefonnummer",
            "notes": "Sonstiges",
            "picture": "Foto",
        }
        help_texts = {"priority": "Kleinere Zahlen stehen weiter vorn."}
        widgets = {
            "notes": forms.Textarea,
            # plain file input: no "currently / clear" text, the template shows the current photo
            "picture": forms.FileInput(attrs={"accept": "image/*"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["notes"].widget.attrs["rows"] = 4
        self.fields["picture"].widget.attrs.pop("class", None)


class TrialGroupForm(MdcFormMixin, forms.ModelForm):
    class Meta:
        model = TrialGroup
        fields = ["name", "notes"]
        labels = {"name": "Name der Gruppe"}
        widgets = {"notes": forms.Textarea}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["notes"].widget.attrs["rows"] = 3


class TrialDateForm(MdcFormMixin, forms.ModelForm):
    class Meta:
        model = TrialDate
        fields = ["date", "session"]
        widgets = {"date": date_widget()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        session = self.fields["session"]
        session.queryset = Session.objects.order_by("day_key", "start_time")
        session.label_from_instance = lambda s: f"{s.day} {s.format_start_time} – {s.title}"


class BaseTrialDateFormSet(forms.BaseInlineFormSet):
    """Dates someone of the group attended are locked: their attendance hangs on date and time.

    Dates nobody of the group came to (e.g. entered wrongly) can still be changed or removed, also past ones.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for form in self.forms:
            trial_date = form.instance
            form.locked = bool(trial_date.pk) and TrainingSessionParticipant.objects.filter(
                tester__trial_group=trial_date.group_id,
                session__session=trial_date.session_id,
                session__date__date=trial_date.date,
            ).exists()
            if form.locked:
                form.fields["date"].disabled = True  # the posted values are ignored, the stored ones kept
                form.fields["session"].disabled = True

    def clean(self):
        super().clean()
        for form in self.forms:
            if form.locked and self._should_delete_form(form):
                raise forms.ValidationError(
                    f"Am {form.instance.date:%d.%m.%Y} war schon jemand aus der Gruppe da – der Termin kann nicht entfernt werden."
                )


# the dates of a group, edited together with it; empty rows are ignored
TrialDateFormSet = forms.inlineformset_factory(
    TrialGroup, TrialDate, form=TrialDateForm, formset=BaseTrialDateFormSet, extra=1, can_delete=True,
)


class PublicEventEditForm(EventContentMixin, MdcFormMixin, forms.ModelForm):
    """The board creates and edits a public event (PublicEventForm is the sign-up)."""

    start_date = forms.DateTimeField(label="Beginn", widget=date_widget())
    end_date = forms.DateTimeField(label="Ende", widget=date_widget())
    deadline = forms.DateTimeField(label="Anmeldung bis", widget=date_widget())
    # filled with the Editor.js output when the form is sent
    content = forms.JSONField(required=False, widget=forms.HiddenInput)

    # only when creating: goes on to the prefilled form of the internal event
    create_internal = forms.BooleanField(label="Auch internes Event für Mitglieder anlegen", required=False)

    asset_owner = "public_event"

    IMAGES = ["header_picture", "thumbnail_long"]
    DOCUMENTS = ["teilnahmebedingungen", "datenschutz", "einverstaendnis"]

    class Meta:
        model = PublicEvent
        fields = [
            "title", "place", "base_costs", "hinweis", "info_only", "start_date", "end_date", "deadline",
            "header_picture", "thumbnail_long", "teilnahmebedingungen", "datenschutz", "einverstaendnis",
            "capture", "content", "project",
        ]
        labels = {
            "title": "Titel",
            "base_costs": "Kosten in € (0 = kostenlos)",
            "hinweis": "Warnhinweis",
            "info_only": "Nur Ankündigung",
            "header_picture": "Titelbild",
            "thumbnail_long": "Vorschaubild Querformat",
            "einverstaendnis": "Einverständniserklärung",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # the previews are optional in the model, but the page for Interessierte needs them
        for name in ["place", "base_costs", *self.IMAGES]:
            self.fields[name].required = True
        self.fields["capture"].widget.attrs["rows"] = 3
        limit_projects(self)
        for name in ["info_only", "create_internal"]:
            self.fields[name].widget.attrs.pop("class", None)  # rendered as chips
        if self.instance.pk:
            del self.fields["create_internal"]
        for name in self.IMAGES + self.DOCUMENTS:  # plain file inputs, opened by the "Datei wählen" button
            self.fields[name].widget = forms.FileInput(attrs={"hidden": True, **({"accept": "image/*"} if name in self.IMAGES else {})})
            self.fields[name].widget.is_required = False  # a hidden input can't show the browser's message

    def clean(self):
        cleaned_data = super().clean()
        start, end = cleaned_data.get("start_date"), cleaned_data.get("end_date")
        if start and end and end < start:
            self.add_error("end_date", "Das Ende liegt vor dem Beginn.")
        return cleaned_data


class PublicEventForm(forms.Form):
    # user-data
    first_name = forms.CharField()
    last_name = forms.CharField()
    birthday = forms.DateField()
    email = forms.EmailField()
    phone = forms.CharField(required=False)
    contact = forms.CharField(required=False)
    confirm = forms.BooleanField()  # privacy policy
    confirm_terms = forms.BooleanField()  # conditions of participation
    inform_ok = forms.BooleanField(required=False)
    captcha = CaptchaField()

    class Meta:
        fields = [
            "first_name",
            "last_name",
            "birthday",
            "email",
            "phone",
            "contact",
            "confirm",
            "confirm_terms",
            "inform_ok",
            "captcha",
        ]


class OrganizerForm(forms.Form):
    first_name = forms.CharField()
    last_name = forms.CharField()
    email = forms.EmailField()
    telephone = forms.CharField()
    notes = forms.CharField(required=False)
    confirm = forms.BooleanField()
    captcha = forms.CharField()
    
    class Meta:
        fields = ["first_name", "last_name", "email", "telephone", "notes", "confirm", 'captcha']
