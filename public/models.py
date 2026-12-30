from django.db import models
from PIL import Image
from django.urls import reverse
from datetime import datetime
from members.models import Chairman, EventDescription, Session, SignupRules, calculate_age
from django.template.defaultfilters import slugify
import markdown

# Create your models here.
## Probetrainingsanmeldungen
class TrialGroup(models.Model):
    """A group of trial participants that comes to a set of trial dates together."""

    name = models.CharField("Name", max_length=100)
    notes = models.TextField("Notizen", blank=True)
    created = models.DateTimeField(auto_now_add=True)
    # set when the board archives the finished group: its participants' personal data is gone then (trials.archive_group)
    archived = models.DateField("Archiviert am", null=True, blank=True)

    class Meta:
        ordering = ["-created"]

    def __str__(self):
        return self.name


class TrialDate(models.Model):
    """One trial date of a group, at a weekly training time (each date can use a different one)."""

    group = models.ForeignKey(TrialGroup, on_delete=models.CASCADE, related_name="trial_dates")
    session = models.ForeignKey(Session, on_delete=models.PROTECT, related_name="trial_dates", verbose_name="Trainingszeit")
    date = models.DateField("Datum")

    class Meta:
        ordering = ["date", "session__start_time"]

    def __str__(self):
        return f"{self.group}: {self.date:%d.%m.%Y} {self.session.title}"


class Tester(models.Model):
    """A trial request; name, birthday and gender are the ones of the person who wants to train."""

    first_name = models.CharField('Vorname', max_length=400)
    last_name = models.CharField('Nachname', max_length=400)
    email = models.CharField('Email', max_length=300)
    birthday = models.DateTimeField('Geburtstag')
    telnr = models.CharField('Telefonnummer', max_length=300, blank=True, null=True)
    sex = models.CharField('Geschlecht', max_length=30)
    notes = models.TextField('Anmerkungen', blank=True, null=True)
    # for minors: the parent who sent the request; email and phone are theirs then
    contact_person = models.CharField("Kontaktperson", max_length=200, blank=True)
    # empty: still waiting for a trial
    trial_group = models.ForeignKey(
        TrialGroup, on_delete=models.SET_NULL, null=True, blank=True, related_name="testers", verbose_name="Probetrainingsgruppe"
    )
    # written by the board, read by the trainers (special arrangements, excused dates, …)
    board_notes = models.TextField("Vorstandsnotizen", blank=True)
    has_consent = models.BooleanField("Einverständniserklärung liegt vor", default=False)
    # after the trial: did the person join? (empty: not decided yet)
    # "member" is set automatically once a member with the same name and birthday is saved (accounts.signals)
    OUTCOMES = [("", "offen"), ("applied", "Antrag abgegeben"), ("member", "Mitglied"), ("declined", "nicht Mitglied geworden")]
    outcome = models.CharField("Ergebnis", max_length=20, choices=OUTCOMES, blank=True)
    # when the sign-up form was sent; empty for sign-ups from before this field existed
    created = models.DateTimeField("Anfrage vom", auto_now_add=True, null=True)

    def __str__(self):
        return f"{self.first_name} {self.last_name}"

    @property
    def age(self):
        return calculate_age(self.birthday) if self.birthday else None


class Teamer(models.Model):
    choices =(
        ("leipzig","Leipzig"),
    )
    priority = models.IntegerField()
    city = models.CharField("Stadt",max_length=30,choices=choices,blank=True)

    picture = models.ImageField("Foto", upload_to="team_pictures/")
    name = models.CharField("Name", max_length=100, default="Jon Doe")
    position = models.CharField("Position", max_length=100, default="Trainer")
    notes = models.TextField("Sonstiges", blank=True)
    public_telnr = models.CharField("Telefonnummer", max_length=100, blank=True, null=True)
    public_email = models.CharField("Email", max_length=150, blank=True, null=True)

    def get_absolute_url(self):
        return reverse('team')

    def save(self):
        super().save()
        img = Image.open(self.picture.path)
        if(img.height > img.width):
            cut = int((img.height-img.width)/2)
            img = img.crop((0, 0+cut, img.width, img.height-cut))
            img2 = img.resize((720,720))
            img2.save(self.picture.path)
        elif(img.width > img.height):
            cut = int((img.width-img.height)/2)
            img = img.crop((0+cut, 0, img.width-cut, img.height))
            img2 = img.resize((720,720))
            img2.save(self.picture.path)

    class Meta:
        ordering = ["priority"]


class PublicEvent(SignupRules, EventDescription, models.Model):

    title = models.CharField("Event-name", max_length=100)
    slug = models.SlugField(unique=True, blank=True, null=True)
    header_picture = models.ImageField("Veranstaltungsbild", upload_to="PublicEvents/Images/Headers")
    thumbnail_long = models.ImageField("Thumbnail Landscape format", upload_to="PublicEvents/Images/Headers",blank=True, null=True)
    thumbnail_high = models.ImageField("Thumbnail Portrait format", upload_to="PublicEvents/Images/Headers",blank=True, null=True)
    place = models.CharField("Veranstaltungsort", max_length=200, blank=True, default="Leipzig")
    capture =  models.TextField("Kurzbeschreibung", blank=True, null=True)
    # Markdown from before the editor; still shown, but no longer editable
    description = models.TextField("Beschreibung", blank=True)
    description_rendered = models.TextField(blank=True, null=True)
    # Editor.js blocks, see members/event_content.py
    content = models.JSONField("Beschreibung", blank=True, null=True)
    deadline = models.DateTimeField("Anmeldung/Abmeldung bis", default= datetime(2020, 11, 14, 1, 54, 52, 799289))
    start_date = models.DateTimeField("Datum Beginn", default= datetime(2020, 11, 14, 1, 54, 52, 799289))
    end_date = models.DateTimeField("Datum Ende", default= datetime(2020, 11, 14, 1, 54, 52, 799289))
    hinweis = models.CharField("Hinweis", blank=True, max_length=50)
    # 0 or empty: free
    base_costs = models.DecimalField("Kosten", blank=True, null=True, max_digits=8, decimal_places=2)
    info_only = models.BooleanField("Nur Ankündigung?",default=False)

    teilnahmebedingungen = models.FileField("Teilnahmebedingungen", upload_to=f"PublicEvents/Docs/",null=True,blank=True)
    datenschutz = models.FileField("Datenschutzerklärung",upload_to=f"PublicEvents/Docs/",null=True,blank=True)
    einverstaendnis = models.FileField("Einverständnis",upload_to=f"PublicEvents/Docs/",null=True,blank=True)

    # board members in charge of the event, shown as contact on its page
    responsible = models.ManyToManyField(Chairman, verbose_name="Verantwortlich", blank=True, related_name="public_events")
    # the project of the internal event, see members.models.Event.save; only used in the finances
    project = models.ForeignKey(
        "finances.Project", on_delete=models.SET_NULL, null=True, blank=True, related_name="public_events", verbose_name="Projekt (Finanzen)"
    )

    #if we query over events, we want the most recent one firsthand
    class Meta:
        ordering = ["start_date"]

    def save(self, *args, **kwargs):
        self.slug = self.slug or self.new_slug()
        self.description_rendered = markdown.markdown(self.description)
        super().save(*args, **kwargs)


    def new_slug(self):
        """From the title, with a number if another event has it already ("jam", "jam-2", …). It is only
        set once: renaming the event keeps its links working."""
        base = slugify(self.title)[:45].strip("-") or "event"
        slug, number = base, 2
        while PublicEvent.objects.filter(slug=slug).exists():
            slug, number = f"{base}-{number}", number + 1
        return slug

    @property
    def card_picture(self):
        """Photo for the event card; the preview image is optional."""
        return self.thumbnail_long or self.header_picture

    #This we need to return the url on creating a new event
    def get_absolute_url(self):
        return reverse('public_event', kwargs={"event_slug": self.slug})

    def __str__(self):
        return f"PublicEvent: {self.title}"



class EventParticipant(models.Model):
    event = models.ForeignKey(PublicEvent, on_delete=models.CASCADE, verbose_name = u"Event_ID", blank=True, null=True)
    first_name = models.CharField("Vorname", max_length=300)
    last_name = models.CharField("Nachname", max_length=300)
    birthday = models.DateTimeField("Geburtsdatum")
    email = models.CharField("Emailadresse", max_length=300)
    phone = models.CharField("Telefonnummer",max_length=30,blank=True,null=True)
    contact = models.CharField("Kontaktmöglichkeit", max_length=200, blank=True,null=True) #for the journey. Dropdown in UI
    invoice = models.DecimalField("Kosten", blank=True, null=True, max_digits=8, decimal_places=2)
    payed = models.BooleanField("Bezahlt", default=False)
    inform_ok = models.BooleanField("Email für Werbung verwenden", default=False)
    notes = models.TextField("Notizen", blank=True, null=True)
    # ticked by the orga on site
    checked_in = models.BooleanField("Eingecheckt", default=False)

    @property
    def reference(self):
        """For the bank transfer, as shown in the list of registrations."""
        return f"Anmeldung/{slugify(self.event.title)}/{self.pk}"

    def __str__(self):
        return f"Participant_{self.first_name}_{self.last_name}"
