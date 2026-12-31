import re
from datetime import date
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.forms import MdcFormMixin
from members.breadcrumbs import trail
from members.roles import board_required

from .importer import FileError, decode, make_plan, read_file, save_plan
from .models import Category, CategorySet, MajorCategory, Project, Transaction, check_categories
from .overview import make_category_tables, make_choices, make_overview, transaction_years

IMPORT_SALT = "finances.import"
IMPORT_MAX_MB = 2


class ImportForm(forms.Form):
    file = forms.FileField(label="Umsatzliste (CSV)")

    def clean_file(self):
        file = self.cleaned_data["file"]
        if file.size > IMPORT_MAX_MB * 1024 * 1024:
            raise forms.ValidationError(f"Die Datei ist größer als {IMPORT_MAX_MB} MB.")
        return file


@login_required
@board_required
def import_transactions(request):
    """Upload of the bank's transaction list: first a preview, then the import.

    The file is not kept on the server: the preview sends it back, signed so it can't be changed in between.
    """
    context = trail(request, "vorstand/finanzen", "Umsätze importieren")
    form = ImportForm()
    if request.method == "POST":
        try:
            if "confirm" in request.POST:
                text = signing.loads(request.POST["confirm"], salt=IMPORT_SALT, max_age=24 * 60 * 60)
                with transaction.atomic():  # nobody else can import between the check for known ones and saving
                    plan = make_plan(read_file(text))
                    save_plan(plan)
                messages.add_message(
                    request, messages.SUCCESS, f"{len(plan.rows)} Buchungen importiert, {plan.assigned} davon automatisch zugeordnet"
                )
                return redirect("finance_index")
            form = ImportForm(request.POST, request.FILES)
            if form.is_valid():
                text = decode(form.cleaned_data["file"].read())
                context["plan"] = make_plan(read_file(text))
                context["confirm"] = signing.dumps(text, salt=IMPORT_SALT, compress=True)
        except FileError as error:
            form.add_error("file", str(error)) if form.is_bound else messages.add_message(request, messages.ERROR, str(error))
        except signing.BadSignature:
            messages.add_message(request, messages.ERROR, "Die Vorschau ist abgelaufen, bitte die Datei noch einmal hochladen")
    return render(request, "finances/import.html", {**context, "form": form})


@login_required
@board_required
def year_overview(request, year=None):
    """The table of a year, by default the latest one with transactions.

    ?teil=tabelle is only the table (htmx, after sorting and to open a group), ?offen=<Line.group> the opened groups.
    """
    years = transaction_years()
    if year is None:
        year = years[0] if years else date.today().year
    elif year not in years:
        raise Http404
    context = {"year": year, "overview": make_overview(year, request.GET.getlist("offen")), "form": CategoryForm()}
    if request.GET.get("teil") == "tabelle":
        return render(request, "finances/_table.html", {**context, "refresh": True})
    return render(request, "finances/overview.html", {
        **trail(request, "vorstand", f"Finanzen {year}", step="finanzen"), **context, "years": years,
    })


@login_required
@board_required
@require_POST
def transaction_area(request, pk):
    """Quick sort (htmx): an unsorted transaction gets its area, or is a transfer between own accounts
    (umbuchung). Without an area it goes back to the unsorted ones."""
    booking = get_object_or_404(Transaction.objects.booked().select_related("project"), pk=pk)
    area = request.POST.get("area", "")
    changed = {"HX-Trigger": "finance-changed"}  # the table reloads itself
    if area:
        if area not in [*MajorCategory.values, "umbuchung"]:
            raise Http404
        if not booking.major and not booking.transfer:  # otherwise somebody else was faster
            if area == "umbuchung":
                booking.transfer = True
            else:
                booking.major_category = area
            booking.save(update_fields=["major_category", "transfer"])
        return HttpResponse(headers=changed)
    with transaction.atomic():
        booking.major_category, booking.transfer = "", False
        if booking.major:  # the area comes from the project
            booking.project = None
        booking.save(update_fields=["major_category", "transfer", "project"])
        booking.categories.clear()  # they belong to the old area
    unsorted = make_overview(booking.date.year)["unsorted"]
    response = render(request, "finances/_unsorted_rows.html", {"unsorted": unsorted})
    response.headers["HX-Trigger"] = changed["HX-Trigger"]
    return response


@login_required
@board_required
@require_POST
def transaction_category(request, pk, set_pk):
    """Slow sort (htmx): the category of one set. Empty: none, or the project's. Answers with the new sums of the set."""
    booking = get_object_or_404(Transaction.objects.booked().select_related("project"), pk=pk)
    category_set = get_object_or_404(CategorySet, pk=set_pk)
    own = booking.categories.filter(category_set=category_set)
    category = None
    if chosen := request.POST.get("category"):
        category = get_object_or_404(
            category_set.categories.filter(major_category=booking.major), pk=chosen if chosen.isdigit() else 0
        )
        if not category.active and category not in own:
            raise Http404
    with transaction.atomic():
        booking.categories.remove(*own)
        if category:
            booking.categories.add(category)
    if not booking.major:  # sent back to the unsorted ones in the meantime
        return HttpResponse(headers={"HX-Trigger": "finance-changed"})
    table, = make_category_tables(booking.date.year, [category_set], [booking.major])
    return render(request, "finances/_category_table.html", {"table": table, "form": CategoryForm(), "oob": True})


@login_required
@board_required
@require_POST
def transaction_description(request, pk):
    """The own text for the table (htmx). Empty: the bank's purpose is shown."""
    booking = get_object_or_404(Transaction.objects.booked(), pk=pk)
    form = forms.modelform_factory(Transaction, fields=["description"])(request.POST, instance=booking)
    if not form.is_valid():  # the field in the table allows no more than the model
        return HttpResponse(status=400)
    form.save()
    return HttpResponse(status=204)


@login_required
@board_required
@require_POST
def transaction_receipt(request, pk):
    """The link to the receipt in the Nextcloud (htmx), answers with its cell. Empty removes it."""
    booking = get_object_or_404(Transaction.objects.booked(), pk=pk)
    form = forms.modelform_factory(Transaction, fields=["invoice_link"])(request.POST, instance=booking)
    if form.is_valid():
        form.save()
        return render(request, "finances/_receipt.html", {"transaction": booking})
    booking.refresh_from_db()  # the form has put the wrong link into it
    return render(request, "finances/_receipt.html", {"transaction": booking, "wrong": request.POST.get("invoice_link", "")})


@login_required
@board_required
@require_POST
def transaction_project(request, pk):
    """The project of a transaction in the table (htmx). It stays in its area; the project's categories change,
    so the answer has its dropdowns, the category tables of the area and the summary."""
    booking = get_object_or_404(Transaction.objects.booked().select_related("project"), pk=pk)
    project, major = None, booking.major
    if chosen := request.POST.get("project"):
        project = get_object_or_404(Project, pk=chosen if chosen.isdigit() else 0)
        if not project.active and project != booking.project:
            raise Http404
    booking.project = project
    if booking.major != major:  # it came from the old project
        booking.major_category = major
    booking.save(update_fields=["project", "major_category"])
    if not booking.major:
        return HttpResponse(headers={"HX-Trigger": "finance-changed"})
    sets = list(CategorySet.objects.all())
    return render(request, "finances/_project_changed.html", {
        "tables": make_category_tables(booking.date.year, sets, [booking.major]), "form": CategoryForm(),
        "transaction": booking, "choices": make_choices(booking, sets), "oob": True,
        "year": booking.date.year, "overview": make_overview(booking.date.year),  # for the summary of the projects
    })


class SplitForm(forms.Form):
    """The part to take off a transaction."""

    amount = forms.CharField(label="Betrag", max_length=20)
    description = forms.CharField(label="Bezeichnung", max_length=200, required=False)

    def __init__(self, *args, booking, **kwargs):
        super().__init__(*args, **kwargs)
        self.booking = booking

    def clean_amount(self):
        """Without a sign it is like the transaction: "3,50" of a cost of 23,50 € is a cost."""
        text = re.sub(r"[\s€]", "", self.cleaned_data["amount"]).replace("−", "-")
        if not re.fullmatch(r"[+-]?(\d+|\d{1,3}(\.\d{3})+)(,\d{1,2})?", text):
            raise forms.ValidationError("Bitte einen Betrag wie 3,50 eingeben.")
        amount, total = Decimal(text.replace(".", "").replace(",", ".")), self.booking.amount
        if text[0] not in "+-":
            if amount >= abs(total):
                raise forms.ValidationError("Der Teil muss kleiner sein als die Buchung.")
            amount = amount if total > 0 else -amount
        if amount in (0, total):
            raise forms.ValidationError("Beide Teile brauchen einen Betrag.")
        if abs(amount) >= 10 ** 10:
            raise forms.ValidationError("Der Betrag ist zu groß.")
        return amount


@login_required
@board_required
def transaction_split(request, pk):
    """The dialog to split a transaction, or to put its parts together again (htmx)."""
    booking = get_object_or_404(Transaction.objects.booked().select_related("split_from"), pk=pk)
    form = SplitForm(request.POST or None, booking=booking)
    if request.method == "POST" and "join" in request.POST and booking.split_from:
        booking.split_from.parts.all().delete()  # the bank's transaction is back as it was before
    elif request.method == "POST" and form.is_valid():
        booking.split(form.cleaned_data["amount"], form.cleaned_data["description"])
    else:
        return render(request, "finances/_split_dialog.html", {"form": form, "transaction": booking})
    response = render(request, "finances/_unsorted_rows.html", {"unsorted": make_overview(booking.date.year)["unsorted"]})
    for name, value in {"HX-Retarget": "#unsorted_rows", "HX-Reswap": "innerHTML", "HX-Trigger": "finance-changed, finance-split"}.items():
        response.headers[name] = value
    return response


class CategoryForm(forms.ModelForm):
    """A line of a category table; the options are only shown when editing."""

    class Meta:
        model = Category
        fields = ["description", "name", "automatic_for", "collapsible", "active"]
        widgets = {
            "description": forms.TextInput(attrs={"placeholder": "Beschreibung", "aria-label": "Beschreibung"}),
            "name": forms.TextInput(attrs={"placeholder": "Kürzel", "aria-label": "Kürzel"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk is None:
            for name in ["automatic_for", "collapsible", "active"]:
                del self.fields[name]
        elif self.instance.major_category != MajorCategory.IDEELL:
            del self.fields["automatic_for"]
        else:
            self.fields["automatic_for"].choices = [("", "–"), *Category.AUTOMATIC]

    def _get_validation_exclusions(self):
        # set and area come from the page; without this the unique constraints would not be checked
        return super()._get_validation_exclusions() - {"category_set", "major_category"}


@login_required
@board_required
def category_table(request, year, set_pk, area):
    """One category table below the year's table (htmx): add, edit (?bearbeiten=<pk>) and delete categories."""
    category_set = get_object_or_404(CategorySet, pk=set_pk)
    if area not in MajorCategory.values:
        raise Http404
    categories = category_set.categories.filter(major_category=area)
    editing, error = None, ""
    if pk := request.POST.get("category") or request.GET.get("bearbeiten"):
        editing = get_object_or_404(categories, pk=pk if pk.isdigit() else 0)
    instance = editing or Category(category_set=category_set, major_category=area)
    form = CategoryForm(instance=instance)
    if request.method == "POST" and (pk := request.POST.get("delete")):
        category = get_object_or_404(categories, pk=pk if pk.isdigit() else 0)
        if category.in_use:
            error = f"„{category.name}“ wird schon verwendet und kann nur ausgeblendet werden."
        else:
            category.delete()
    elif request.method == "POST":
        form = CategoryForm(request.POST, instance=instance)
        if form.is_valid():
            used = editing and editing.in_use
            form.save()
            editing, form = None, CategoryForm()
            if used:  # it is also shown in the table above
                return HttpResponse(headers={"HX-Refresh": "true"})
    table, = make_category_tables(year, [category_set], [area])
    return render(request, "finances/_category_table.html", {"table": table, "form": form, "editing": editing, "error": error})


@login_required
@board_required
@require_POST
def category_set_create(request, year):
    """A new set is a new column in every area."""
    form = forms.modelform_factory(CategorySet, fields=["name"])(request.POST)
    if form.is_valid():
        form.save()
        messages.add_message(request, messages.SUCCESS, "Kategorien-Set angelegt")
    else:
        messages.add_message(request, messages.ERROR, "Bitte einen Namen eingeben, den es noch nicht gibt")
    return redirect(reverse("finance_index") if year not in transaction_years() else reverse("finance_year", args=[year]))


class ProjectForm(MdcFormMixin, forms.ModelForm):
    """A project with one dropdown per category set."""

    class Meta:
        model = Project
        fields = ["name", "tag", "major_category", "active", "notes"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["active"].widget.attrs.pop("class", None)  # rendered as a chip
        self.fields["notes"].widget.attrs["rows"] = 3
        own = {category.category_set_id: category for category in self.instance.categories.all()} if self.instance.pk else {}
        self.set_names = []
        for category_set in CategorySet.objects.all():
            current = own.get(category_set.pk)
            categories = category_set.categories.filter(Q(active=True) | Q(pk=current.pk if current else None))
            # by area; the page only shows the ones of the chosen area
            groups = [(label, [(c.pk, c.name) for c in categories if c.major_category == area]) for area, label in MajorCategory.choices]
            field = forms.TypedChoiceField(
                label=category_set.name, required=False, initial=current.pk if current else "", empty_value=None,
                coerce={str(c.pk): c for c in categories}.get, choices=[("", "–"), *(group for group in groups if group[1])],
            )
            field.widget.attrs.update({"class": self.fields["major_category"].widget.attrs.get("class", ""), "data-by-area": ""})
            name = f"set_{category_set.pk}"
            self.fields[name] = field
            self.set_names.append(name)

    @property
    def set_fields(self):
        return [self[name] for name in self.set_names]

    def clean(self):
        data = super().clean()
        self.categories = [data[name] for name in self.set_names if data.get(name)]
        check_categories(self.categories, data.get("major_category", ""))
        return data

    def save(self, commit=True):
        project = super().save(commit)
        project.categories.set(self.categories)
        return project


@login_required
@board_required
def project_list(request):
    """All projects with the balance of their transactions, over all years."""
    booked = Q(transactions__transfer=False, transactions__parts=None)
    projects = (
        Project.objects.annotate(balance=Sum("transactions__amount", filter=booked), count=Count("transactions", filter=booked))
        .prefetch_related("categories__category_set", "events", "public_events").order_by("-active", "-tag")
    )
    return render(request, "finances/project_list.html", {
        **trail(request, "vorstand/finanzen", "Finanzprojekte", step="projekte", fixed=True), "projects": projects,
    })


@login_required
@board_required
def project_edit(request, pk=None):
    """Create, edit or delete a project. The ones of events are created with the event (members.models.Event)."""
    project = get_object_or_404(Project, pk=pk) if pk else None
    events = project.linked_events if project else []
    # events would only create it again
    deletable = project and not events and not project.transactions.exists()
    title = project.tag if project else "Neues Finanzprojekt"
    form = ProjectForm(request.POST or None, instance=project)
    if request.method == "POST" and "delete" in request.POST:
        if deletable:
            project.delete()
            messages.add_message(request, messages.SUCCESS, "Finanzprojekt gelöscht")
        else:
            messages.add_message(request, messages.ERROR, "Es gibt schon Buchungen oder eine Veranstaltung dazu")
        return redirect("finance_projects")
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            form.save()
        messages.add_message(request, messages.SUCCESS, "Finanzprojekt gespeichert")
        return redirect("finance_projects")
    return render(request, "finances/project_form.html", {
        **trail(request, "vorstand/finanzen/projekte", title, fixed=True),
        "form": form, "title": title, "events": events, "deletable": deletable,
    })
