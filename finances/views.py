from datetime import date

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render

from members.breadcrumbs import trail
from members.roles import board_required

from .importer import FileError, decode, make_plan, read_file, save_plan
from .overview import make_overview, transaction_years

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
    """The table of a year, by default the latest one with transactions."""
    years = transaction_years()
    if year is None:
        year = years[0] if years else date.today().year
    elif year not in years:
        raise Http404
    return render(request, "finances/overview.html", {
        **trail(request, "vorstand", f"Finanzen {year}", step="finanzen"),
        "years": years, "year": year, "overview": make_overview(year),
    })
