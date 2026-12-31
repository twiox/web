"""Import of the bank's transaction list (CSV export of the Skatbank).

read_file() turns the export into unsaved transactions, make_plan() finds out which of them are new
and assigns what it can, save_plan() stores them and updates the balances. The page shows the plan
first and makes it again from the same file when it is confirmed (finances/views.py).

Assigned automatically, only when a transaction is imported, so later changes are never overwritten:
- membership fees: by the mandate reference of the member
- TAE: "TAE" in the purpose and a paid trainer invoice with the same sum around the same date
- projects: the purpose starts with the project's tag
"""
import csv
import io
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction as db_transaction

from members.models import Profile
from trainer.models import TrainingSessionInvoice

from .models import Account, AccountBalance, Category, MajorCategory, Project, Transaction

ACCOUNT, IBAN, DATE, NAME = "Bezeichnung Auftragskonto", "IBAN Auftragskonto", "Buchungstag", "Name Zahlungsbeteiligter"
PURPOSE, AMOUNT, CURRENCY, BALANCE = "Verwendungszweck", "Betrag", "Waehrung", "Saldo nach Buchung"
MANDATE = "Mandatsreferenz"
COLUMNS = [ACCOUNT, IBAN, DATE, NAME, PURPOSE, AMOUNT, CURRENCY, BALANCE, MANDATE]

# how far the booking and the day the invoice was marked as paid can be apart
INVOICE_DAYS = 31


class FileError(Exception):
    """The file can't be imported; the message is shown to the board."""


@dataclass
class Row:
    """A new transaction with what was assigned to it; the categories can only be linked once it is saved."""

    transaction: Transaction
    categories: list = field(default_factory=list)
    hint: str = ""

    @property
    def assigned(self):
        return bool(self.transaction.major_category or self.transaction.project)


@dataclass
class Plan:
    rows: list  # the new transactions, oldest first
    known: int  # transactions that were imported before
    new_accounts: list
    warnings: list

    @property
    def assigned(self):
        return sum(row.assigned for row in self.rows)

    @property
    def open(self):
        return len(self.rows) - self.assigned


def decode(data):
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise FileError("Die Datei konnte nicht gelesen werden. Ist es der CSV-Export der Bank?")


def parse_amount(text):
    """"-1.234,56" as a Decimal."""
    value = Decimal(text.strip().replace(".", "").replace(",", "."))
    if not value.is_finite():
        raise InvalidOperation
    return value


def read_file(text):
    """{account name: [unsaved transactions, oldest first]}"""
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=";")
    missing = [column for column in COLUMNS if column not in (reader.fieldnames or [])]
    if missing:
        raise FileError(f"In der Datei fehlen Spalten: {', '.join(missing)}. Ist es der CSV-Export der Bank?")
    accounts, ibans = defaultdict(list), defaultdict(set)
    for line in reader:
        if not any(value for value in line.values()):
            continue
        try:
            name, amount, balance = line[ACCOUNT].strip(), parse_amount(line[AMOUNT]), parse_amount(line[BALANCE])
            day = datetime.strptime(line[DATE].strip(), "%d.%m.%Y").date()
            other, currency = " ".join(line[NAME].split())[:200], line[CURRENCY].strip()
            purpose, mandate = " ".join(line[PURPOSE].split()), line[MANDATE].strip()[:40]
        except (InvalidOperation, ValueError, AttributeError):  # AttributeError: the line is too short
            raise FileError(f"Zeile {reader.line_num} konnte nicht gelesen werden (Datum, Betrag oder Saldo).")
        if not name or currency != "EUR":
            raise FileError(f"Zeile {reader.line_num}: kein Kontoname oder eine andere Währung als EUR.")
        ibans[name].add(line[IBAN].strip())
        accounts[name].append(Transaction(
            date=day, amount=amount, balance_after=balance, purpose=purpose, mandate_reference=mandate,
            sender=other if amount > 0 else name[:200], recipient=name[:200] if amount > 0 else other,
        ))
    if not accounts:
        raise FileError("Die Datei enthält keine Buchungen.")
    for name, transactions in accounts.items():
        # IBANs are not stored, so two accounts with the same name would be mixed up
        if len(ibans[name]) > 1:
            raise FileError(f"Die Datei enthält mehrere Konten mit dem Namen „{name}“. Bitte bei der Bank unterschiedlich benennen.")
        accounts[name] = oldest_first(name, transactions)
    return accounts


def oldest_first(name, transactions):
    """The bank lists the newest first. Every balance has to follow from the one before, else lines are missing."""
    for ordered in (transactions[::-1], transactions):
        if all(old.balance_after + new.amount == new.balance_after for old, new in zip(ordered, ordered[1:])):
            return ordered
    raise FileError(f"Die Salden von „{name}“ passen nicht zusammen. Bitte die ungefilterte und unveränderte Liste der Bank hochladen.")


def make_plan(accounts):
    plan = Plan(rows=[], known=0, new_accounts=[], warnings=[])
    for name, transactions in accounts.items():
        account = Account.objects.filter(name=name).first()
        if account is None:
            account = Account(name=name)
            plan.new_accounts.append(account)
        new = new_transactions(account, transactions)
        if len(new) == len(transactions):
            plan.warnings += gap_warnings(account, transactions)
        plan.known += len(transactions) - len(new)
        for transaction in new:
            transaction.account = account
            plan.rows.append(Row(transaction))
    assign(plan.rows)
    return plan


def new_transactions(account, transactions):
    """Without the ones imported before. Counted, because the same amount can lead to the same balance
    twice on one day (a fee comes in, is returned and comes in again)."""
    if account.pk is None:
        return transactions
    known = Counter(
        account.transactions.from_bank().filter(date__range=(transactions[0].date, transactions[-1].date))
        .values_list("date", "amount", "balance_after")
    )
    new = []
    for transaction in transactions:
        key = (transaction.date, transaction.amount, transaction.balance_after)
        if known[key]:
            known[key] -= 1
        else:
            new.append(transaction)
    return new


def gap_warnings(account, transactions):
    """If nothing in the file was imported before: does it connect to the transactions around it?"""
    if account.pk is None:
        return []
    first, last = transactions[0], transactions[-1]
    before = account.transactions.from_bank().filter(date__lte=first.date).first()  # newest first
    after = account.transactions.from_bank().filter(date__gte=last.date).last()
    warnings = []
    if before and before.balance_after != first.balance_after - first.amount:
        warnings.append(f"Zwischen dem {before.date:%d.%m.%Y} und dem {first.date:%d.%m.%Y} fehlen Buchungen auf „{account}“.")
    if after and after.balance_after - after.amount != last.balance_after:
        warnings.append(f"Zwischen dem {last.date:%d.%m.%Y} und dem {after.date:%d.%m.%Y} fehlen Buchungen auf „{account}“.")
    return warnings


def assign(rows):
    automatic = defaultdict(list)
    for category in Category.objects.filter(active=True, automatic_for__isnull=False).select_related("category_set"):
        automatic[category.automatic_for].append(category)
    assign_projects(rows)
    assign_fees(rows, automatic[Category.MEMBERSHIP_FEE])
    assign_trainer_fees(rows, automatic[Category.TRAINER_FEE])


def assign_projects(rows):
    projects = {project.tag.casefold(): project for project in Project.objects.prefetch_related("categories__category_set")}
    for row in rows:
        words = row.transaction.purpose.split(maxsplit=1)
        if words:
            row.transaction.project = projects.get(words[0].replace("_", ".").casefold())


def assign_fees(rows, categories):
    references = {row.transaction.mandate_reference for row in rows if row.transaction.mandate_reference}
    members = defaultdict(list)
    for profile in Profile.objects.filter(mandatsref__in=references).select_related("user"):
        members[profile.mandatsref].append(profile)
    for row in rows:
        reference = row.transaction.mandate_reference
        found = members.get(reference, [])
        if len(found) == 1:
            row.transaction.profile = found[0]
            row.transaction.major_category, row.categories = MajorCategory.IDEELL, categories
        elif found:
            row.hint = f"Mandatsreferenz {reference} haben mehrere Mitglieder"
        elif reference and row.transaction.amount > 0:  # debits have the references of other companies
            row.hint = f"Kein Mitglied mit Mandatsreferenz {reference}"


def assign_trainer_fees(rows, categories):
    """The invoice itself is only linked if the recipient is its trainer: several can have the same sum."""
    invoices = list(
        TrainingSessionInvoice.objects.filter(date_payed__isnull=False, total_money__isnull=False, transactions__isnull=True)
        .select_related("trainer__user")
    )
    for row in rows:
        transaction = row.transaction
        if transaction.amount >= 0 or not re.search(r"\bTAE\b", transaction.purpose, re.IGNORECASE):
            continue
        matching = [
            invoice for invoice in invoices
            if round(Decimal(invoice.total_money), 2) == -transaction.amount
            and abs(invoice.date_payed.date() - transaction.date) <= timedelta(days=INVOICE_DAYS)
        ]
        if not matching:
            row.hint = "TAE, aber keine bezahlte Abrechnung mit dieser Summe"
            continue
        transaction.major_category, row.categories = MajorCategory.IDEELL, categories
        named = [invoice for invoice in matching if is_recipient(invoice.trainer, transaction.recipient)]
        if named:
            transaction.trainer_invoice = min(named, key=lambda invoice: abs(invoice.date_payed.date() - transaction.date))
            invoices.remove(transaction.trainer_invoice)
        else:
            row.hint = "Abrechnung nicht eindeutig"


def is_recipient(trainer, recipient):
    if trainer is None or not trainer.user.last_name:
        return False
    names = f"{trainer.user.first_name} {trainer.user.last_name}".casefold().split()
    return set(names) <= set(re.split(r"[\s,]+", recipient.casefold()))


@db_transaction.atomic
def save_plan(plan):
    for account in plan.new_accounts:
        account.save()
    for row in plan.rows:
        row.transaction.account = row.transaction.account  # takes over the pk of a new account
        row.transaction.save()
    link = Transaction.categories.through
    link.objects.bulk_create(
        link(transaction_id=row.transaction.pk, category_id=category.pk) for row in plan.rows for category in row.categories
    )
    for account in {row.transaction.account for row in plan.rows}:
        update_balances(account)


def update_balances(account, today=None):
    """The balance at the end of every finished month that has transactions. Runs after every import,
    so a month that was only partly in the last file is corrected by the next one."""
    today = today or date.today()
    last = {}
    for day, balance in account.transactions.from_bank().order_by("date", "pk").values_list("date", "balance_after"):
        last[day.year, day.month] = balance
    for (year, month), balance in last.items():
        month_end = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
        if month_end < today:
            AccountBalance.objects.update_or_create(account=account, date=month_end, defaults={"balance": balance})
