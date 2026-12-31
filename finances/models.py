"""The club's finances: bank transactions, sorted into tax areas and categories, and monthly balances.

Transactions come from the bank's transaction list (CSV). IBANs are not stored, the names are enough.
"""
import re
import unicodedata

from django.core.exceptions import ValidationError
from django.db import models, transaction as db_transaction
from django.db.models import Case, F, Value, When
from django.db.models.functions import Coalesce, NullIf
from django.utils.formats import number_format


class MajorCategory(models.TextChoices):
    """The four tax areas of a non-profit club; fixed."""

    IDEELL = "ideell", "Ideeller Bereich"
    ZWECKBETRIEB = "zweckbetrieb", "Zweckbetrieb"
    WIRTSCHAFTLICH = "wirtschaftlich", "Wirtschaftlicher Geschäftsbetrieb"
    VERMOEGEN = "vermoegen", "Vermögensverwaltung"


class CategorySet(models.Model):
    """A way to bundle the transactions, e.g. for the tax office or for a sports association.

    The board creates the sets and their categories; a transaction has at most one category of each set.
    """

    name = models.CharField("Name", max_length=100, unique=True)

    class Meta:
        verbose_name = "Kategorien-Set"
        verbose_name_plural = "Kategorien-Sets"
        ordering = ["name"]

    def __str__(self):
        return self.name


class Category(models.Model):
    """One category (tag) of a set; it belongs to one of the four areas and is only offered there."""

    # what the import recognises by itself; it then assigns the category marked for it in every set
    MEMBERSHIP_FEE, TRAINER_FEE = "membership_fee", "trainer_fee"
    AUTOMATIC = [(MEMBERSHIP_FEE, "Mitgliedsbeiträge"), (TRAINER_FEE, "TAE")]

    category_set = models.ForeignKey(CategorySet, on_delete=models.PROTECT, related_name="categories", verbose_name="Set")
    major_category = models.CharField("Bereich", max_length=20, choices=MajorCategory.choices)
    name = models.CharField("Kürzel", max_length=150)
    description = models.CharField("Beschreibung", max_length=200, blank=True)
    # null instead of "": only one category per set for each, but any number without
    automatic_for = models.CharField("Automatisch für", max_length=20, choices=AUTOMATIC, null=True, blank=True)
    collapsible = models.BooleanField(
        "Zusammenklappbar", default=False, help_text="In der Übersicht eine Zeile pro Monat, die sich aufklappen lässt."
    )
    # switched off instead of deleted, so old transactions keep their category
    active = models.BooleanField("Aktiv", default=True)

    class Meta:
        verbose_name = "Kategorie"
        verbose_name_plural = "Kategorien"
        ordering = ["category_set__name", "name"]
        constraints = [
            models.UniqueConstraint(fields=["category_set", "major_category", "name"], name="unique_category_name"),
            models.UniqueConstraint(fields=["category_set", "automatic_for"], name="unique_category_automatic"),
        ]

    def clean(self):
        super().clean()
        if self.automatic_for and self.major_category != MajorCategory.IDEELL:
            raise ValidationError({"automatic_for": "Mitgliedsbeiträge und TAE gehören zum Ideellen Bereich."})
        old = Category.objects.filter(pk=self.pk).first() if self.pk else None
        if old and old.major_category != self.major_category and old.in_use:
            raise ValidationError({"major_category": "Die Kategorie wird schon verwendet, ihr Bereich kann nicht mehr geändert werden."})

    @property
    def group_label(self):
        return self.get_automatic_for_display() or self.name

    @property
    def in_use(self):
        return self.projects.exists() or self.transactions.exists()

    def __str__(self):
        return f"{self.category_set}: {self.name}"


def check_categories(categories, major):
    """For the forms: the categories have to belong to the area, and two of one set would count a
    transaction twice in that set's sums."""
    seen = {}
    for category in categories:
        if category.major_category != major:
            raise ValidationError(f"„{category}“ gehört zum Bereich {category.get_major_category_display()}.")
        other = seen.setdefault(category.category_set_id, category)
        if other != category:
            raise ValidationError(f"Nur eine Kategorie pro Set: „{other}“ und „{category}“ gehen nicht zusammen.")


class Categorized(models.Model):
    """The major category and the categories of the sets, shared by projects and transactions; all optional."""

    major_category = models.CharField("Bereich", max_length=20, choices=MajorCategory.choices, blank=True)
    categories = models.ManyToManyField(Category, blank=True, related_name="%(class)ss", verbose_name="Kategorien")

    class Meta:
        abstract = True


class ProjectManager(models.Manager):
    def create_for_event(self, title, day):
        """With a tag like "2026-11.Jam-in-Halle"; a number is added if it is taken."""
        # as it is typed into bank transfers: no spaces and umlauts
        name = title.translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"}))
        name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
        name = re.sub("[^A-Za-z0-9]+", "-", name).strip("-") or "Event"
        length = Project._meta.get_field("tag").max_length
        base = tag = f"{day:%Y-%m}.{name}"[:length].rstrip("-")
        number = 2
        while self.filter(tag__iexact=tag).exists():
            tag = f"{base[:length - 3].rstrip('-')}-{number}"
            number += 1
        return self.create(name=title, tag=tag)


class Project(Categorized):
    """A bundle of transactions in the finances, not to be confused with an event: every event gets one when it is
    saved (members.models.Event), the others are created in the finances. All are only edited there.

    Its categories are the default for its transactions; a transaction can have its own instead.
    """

    name = models.CharField("Name", max_length=150)
    tag = models.CharField(
        "Projektkürzel", max_length=40, unique=True,
        help_text="Ohne Leerzeichen. Buchungen, deren Verwendungszweck damit beginnt, werden automatisch zugeordnet.",
    )
    notes = models.TextField("Notizen", blank=True)
    active = models.BooleanField("Aktiv", default=True)

    class Meta:
        verbose_name = "Finanzprojekt"
        verbose_name_plural = "Finanzprojekte"
        ordering = ["-tag"]  # they start with the month: newest first

    objects = ProjectManager()

    @property
    def linked_events(self):
        """The events it belongs to; a public event only if it has no internal one."""
        internal = list(self.events.all())
        return internal + [event for event in self.public_events.all() if event.pk not in {i.public_event_id for i in internal}]

    def clean(self):
        super().clean()
        self.tag = self.tag.strip().replace("_", ".")  # as the bank does in the purpose
        # the import compares it with the first word of the purpose, in any case ("Jam-26" is "JAM-26")
        if len(self.tag.split()) > 1:
            raise ValidationError({"tag": "Das Kürzel darf keine Leerzeichen enthalten."})
        if Project.objects.filter(tag__iexact=self.tag).exclude(pk=self.pk).exists():
            raise ValidationError({"tag": "Dieses Kürzel gibt es schon."})

    def __str__(self):
        return f"{self.name} ({self.tag})"


class Account(models.Model):
    """A bank account of the club, recognised by its name in the bank's transaction list."""

    name = models.CharField("Name", max_length=150, unique=True)

    class Meta:
        verbose_name = "Konto"
        verbose_name_plural = "Konten"
        ordering = ["name"]

    def __str__(self):
        return self.name


class AccountBalance(models.Model):
    """The balance at the end of a month, taken from the imported transactions."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="balances", verbose_name="Konto")
    date = models.DateField("Datum")
    balance = models.DecimalField("Kontostand", max_digits=12, decimal_places=2)

    class Meta:
        verbose_name = "Kontostand"
        verbose_name_plural = "Kontostände"
        ordering = ["-date", "account"]
        constraints = [models.UniqueConstraint(fields=["account", "date"], name="unique_balance_per_day")]

    def __str__(self):
        return f"{self.account}, {self.date:%d.%m.%Y}: {self.balance} €"


class TransactionQuerySet(models.QuerySet):
    def from_bank(self):
        """As in the bank's list: for the balances and to recognise known ones. Without the parts of a split one."""
        return self.filter(split_from=None)

    def booked(self):
        """What is sorted and summed up: the parts instead of the transaction they were split from."""
        return self.filter(parts=None)

    def with_major(self):
        """Adds effective_major: the own major category, else the project's. For filters and sums;
        a single transaction has the property major."""
        return self.annotate(
            effective_major=Case(
                When(transfer=True, then=Value("")),
                default=Coalesce(NullIf("major_category", Value("")), F("project__major_category"), Value("")),
            )
        )


class Transaction(Categorized):
    """One line of the bank's transaction list. Without an own major category, or without
    a category of a set, the one of the project counts."""

    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="transactions", verbose_name="Konto")

    # from the bank
    sender = models.CharField("Von", max_length=200, blank=True)
    recipient = models.CharField("An", max_length=200, blank=True)
    date = models.DateField("Buchungstag")
    purpose = models.TextField("Verwendungszweck", blank=True)
    amount = models.DecimalField("Betrag", max_digits=12, decimal_places=2, help_text="Ausgaben sind negativ.")
    # otherwise identical bookings on the same day differ in this
    balance_after = models.DecimalField("Saldo nach Buchung", max_digits=12, decimal_places=2)
    mandate_reference = models.CharField("Mandatsreferenz", max_length=40, blank=True)

    # added by the club
    # the parts of e.g. a returned debit (the fee and the bank's charge). They add up to the amount of the bank's
    # transaction, which stays as it is; see split() and booked()
    split_from = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="parts", verbose_name="Teil von"
    )
    # between two own accounts: neither income nor costs, so it has no area
    transfer = models.BooleanField("Umbuchung", default=False, help_text="Zwischen eigenen Konten, zählt nicht als Einnahme oder Ausgabe.")
    description = models.CharField("Bezeichnung", max_length=200, blank=True, help_text="Für die Übersicht, statt des Verwendungszwecks.")
    invoice_link = models.URLField("Rechnung (Nextcloud)", max_length=500, blank=True)
    project = models.ForeignKey(
        Project, on_delete=models.PROTECT, null=True, blank=True, related_name="transactions", verbose_name="Projekt"
    )
    # the bookings stay when an account is deleted
    profile = models.ForeignKey(
        "members.Profile", on_delete=models.SET_NULL, null=True, blank=True, related_name="transactions",
        verbose_name="Mitglied (Beitrag)",
    )
    trainer_invoice = models.ForeignKey(
        "trainer.TrainingSessionInvoice", on_delete=models.SET_NULL, null=True, blank=True, related_name="transactions",
        verbose_name="Trainer*innen-Abrechnung",
    )
    # becomes a link once the fundings have their own model
    funding_tag = models.CharField("Förderung", max_length=100, blank=True)

    objects = TransactionQuerySet.as_manager()

    class Meta:
        verbose_name = "Buchung"
        verbose_name_plural = "Buchungen"
        ordering = ["-date", "-pk"]
        indexes = [models.Index(fields=["account", "date"], name="transaction_account_date")]

    @property
    def counterparty(self):
        """The other side; one of sender and recipient is always our own account."""
        return self.sender if self.amount > 0 else self.recipient

    @property
    def bank_label(self):
        return self.purpose or self.counterparty or "–"

    @property
    def bank_details(self):
        """Everything the bank tells about it, for the hover text: who it is from or to, and the purpose."""
        part = f"Teil von {number_format(self.split_from.amount, 2)} €" if self.split_from else ""
        who = f"{'Von' if self.amount > 0 else 'An'}: {self.counterparty}" if self.counterparty else ""
        return "\n".join(filter(None, [part, who, self.purpose]))

    @db_transaction.atomic
    def split(self, amount, description=""):
        """Takes a part with this amount off, unsorted. The rest keeps everything else. A part can be split again."""
        original = self.split_from or self
        common = {
            name: getattr(self, name)
            for name in ["account", "sender", "recipient", "date", "purpose", "balance_after", "mandate_reference", "invoice_link"]
        }
        if self.split_from:
            self.amount -= amount
            self.save(update_fields=["amount"])
        else:
            rest = Transaction.objects.create(
                **common, split_from=self, amount=self.amount - amount,
                **{name: getattr(self, name) for name in [
                    "major_category", "transfer", "description", "project", "profile", "trainer_invoice", "funding_tag",
                ]},
            )
            rest.categories.set(self.categories.all())
        return Transaction.objects.create(**common, split_from=original, amount=amount, description=description)

    @property
    def major(self):
        if self.transfer:
            return ""
        return self.major_category or (self.project.major_category if self.project else "")

    @property
    def major_label(self):
        return MajorCategory(self.major).label if self.major else ""

    @property
    def effective_categories(self):
        """One category per set: the own one, else the project's. Without the ones of other areas, e.g.
        of the project if the transaction has another area."""
        candidates = [*(self.project.categories.all() if self.project else []), *self.categories.all()]
        by_set = {c.category_set_id: c for c in candidates if c.major_category == self.major}
        return sorted(by_set.values(), key=lambda c: (c.category_set.name, c.name))

    def __str__(self):
        return f"{self.date:%d.%m.%Y}: {self.amount} €"
