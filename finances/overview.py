"""The table of a year: per month the transactions of the four major categories side by side, their
sums, and a check whether they add up to what happened on the accounts."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import zip_longest

from .models import Account, Category, CategorySet, MajorCategory, Transaction


def transaction_years():
    return [day.year for day in Transaction.objects.dates("date", "year", order="DESC")]


@dataclass
class Line:
    """One line of a major category: a transaction, or the collapsed ones of a category."""

    label: str
    project: object
    categories: list  # the name in each category set, or ""
    amount: object
    count: int = 1
    group: str = ""  # only the line of a collapsible category: its key
    opened: bool = False
    in_group: bool = False  # listed below the line of its opened group
    receipt: str = ""
    from_bank: bool = False  # no own description yet: the label is the purpose
    transaction: object = None  # not for a group; it can be sorted
    choices: list = field(default_factory=list)  # a Choice per set, not for a group


@dataclass
class Choice:
    """The dropdown of a category set: the transaction's own category, or without one the project's."""

    category_set: object
    own: object
    inherited: object


@dataclass
class Area:
    """One of the major categories, with its columns for the whole year."""

    key: str
    label: str
    has_projects: bool = False
    sets: list = field(default_factory=list)
    tables: list = field(default_factory=list)  # a CategoryTable per set

    @property
    def span(self):
        return 3 + self.has_projects + len(self.sets)

    @property
    def label_span(self):
        return self.span - 1


@dataclass
class Month:
    start: date
    rows: list  # each: [(area, line or None)]
    sums: list  # [(label, [(area, amount)])]
    balances: list  # (account, balance)
    booked: object  # the sorted transactions
    change: object  # the difference of the balances
    open: int

    @property
    def end(self):
        return end_of_month(self.start)

    @property
    def assets(self):
        return sum(balance for _, balance in self.balances)

    @property
    def correct(self):
        return self.booked == self.change

    @property
    def span(self):
        return len(self.rows) + len(self.sums)


def end_of_month(day):
    return date(day.year + day.month // 12, day.month % 12 + 1, 1) - timedelta(days=1)


@dataclass
class CategoryTable:
    """The categories a set has in one area, with their sums of the year."""

    year: int
    category_set: object
    area: str
    rows: list  # [(category, sum)]
    without: object  # the sum of the transactions without a category of this set
    total: object

    @property
    def area_label(self):
        return MajorCategory(self.area).label


def year_transactions(year):
    return (
        Transaction.objects.filter(date__year=year).order_by("date", "pk")
        .select_related("project").prefetch_related("categories__category_set", "project__categories__category_set")
    )


def make_category_tables(year, sets, areas, transactions=None):
    """[CategoryTable] of every area and set."""
    sums, totals = defaultdict(int), defaultdict(int)
    for transaction in year_transactions(year) if transactions is None else transactions:
        totals[transaction.major] += transaction.amount
        for category in transaction.effective_categories:
            sums[category.pk] += transaction.amount
    categories = defaultdict(list)
    for category in Category.objects.filter(category_set__in=sets):
        categories[category.major_category, category.category_set_id].append((category, sums[category.pk]))
    tables = []
    for area in areas:
        for category_set in sets:
            rows = categories[area, category_set.pk]
            without = totals[area] - sum(amount for _, amount in rows)
            tables.append(CategoryTable(year, category_set, area, rows, without, totals[area]))
    return tables


def make_overview(year, opened=()):
    """{"areas": [Area], "span": columns without the month, "months": [Month], "unsorted": [Transaction]},
    only months with transactions. opened: the groups (Line.group) whose transactions are listed."""
    transactions = list(year_transactions(year))
    sets = list(CategorySet.objects.all())
    by_month = defaultdict(lambda: defaultdict(list))
    projects, unsorted = set(), []
    for transaction in transactions:
        by_month[transaction.date.replace(day=1)][transaction.major].append(transaction)
        if not transaction.major:
            unsorted.append(transaction)
        elif transaction.project_id:
            projects.add(transaction.major)
    areas = [Area(key, label, key in projects, sets) for key, label in MajorCategory.choices]
    tables = make_category_tables(year, sets, [area.key for area in areas], transactions)
    for area in areas:
        area.tables = [table for table in tables if table.area == area.key]
    balances = Balances()
    return {
        "areas": areas,
        "span": sum(area.span for area in areas),
        "unsorted": unsorted[::-1],  # newest first
        "months": [make_month(start, by_month[start], areas, sets, balances, opened) for start in sorted(by_month)],
    }


def make_month(start, by_area, areas, sets, balances, opened):
    lines = [make_lines(by_area[area.key], sets, opened) for area in areas]
    amounts = [[transaction.amount for transaction in by_area[area.key]] for area in areas]
    totals = [sum(a) for a in amounts]
    return Month(
        start=start,
        rows=[list(zip(areas, row)) for row in zip_longest(*lines)],
        sums=[
            ("Ausgaben", list(zip(areas, [sum(x for x in a if x < 0) for a in amounts]))),
            ("Einnahmen", list(zip(areas, [sum(x for x in a if x > 0) for a in amounts]))),
            ("Gesamt", list(zip(areas, totals))),
        ],
        balances=balances.at_end_of(start), change=balances.change_in(start),
        booked=sum(totals),
        open=len(by_area[""]),  # without a major category
    )


def make_lines(transactions, sets, opened):
    """The collapsible categories first, one line each, followed by their transactions if opened. Only transactions
    with the same project and categories are put together, so every column stays right."""
    groups, single = {}, []
    for transaction in transactions:
        categories = transaction.effective_categories
        names = {category.category_set_id: category.name for category in categories}
        line = Line(
            transaction.description or transaction.purpose or transaction.counterparty or "–", transaction.project,
            [names.get(category_set.pk, "") for category_set in sets], transaction.amount,
            receipt=transaction.invoice_link, from_bank=not transaction.description,
            transaction=transaction, choices=make_choices(transaction, sets),
        )
        collapsible = next((category for category in categories if category.collapsible), None)
        if not collapsible:
            single.append(line)
            continue
        key = "-".join(map(str, [f"{transaction.date:%Y-%m}", transaction.project_id or 0, *(c.pk for c in categories)]))
        if key not in groups:
            groups[key] = Line(collapsible.group_label, line.project, line.categories, 0, count=0, group=key, opened=key in opened), []
        group, members = groups[key]
        group.amount += line.amount
        group.count += 1
        if group.opened:
            line.in_group = True
            members.append(line)
    return [*(line for group, members in groups.values() for line in [group, *members]), *single]


def make_choices(transaction, sets):
    def by_set(categories):
        return {category.category_set_id: category for category in categories if category.major_category == transaction.major}

    own = by_set(transaction.categories.all())
    inherited = by_set(transaction.project.categories.all()) if transaction.project else {}
    return [Choice(category_set, own.get(category_set.pk), inherited.get(category_set.pk)) for category_set in sets]


class Balances:
    """The balances of all accounts at the end of any month: from the transactions, for accounts
    without a transaction list from the balances entered in the admin."""

    def __init__(self):
        self.accounts = []
        for account in Account.objects.prefetch_related("balances"):
            known = {balance.date: balance.balance for balance in account.balances.all()}
            transactions = list(account.transactions.order_by("date", "pk").values_list("date", "amount", "balance_after"))
            for day, _, balance in transactions:
                known[end_of_month(day)] = balance
            opening = None
            if transactions:  # the balance before the first transaction, for the first month
                day, amount, balance = transactions[0]
                opening = (day, balance - amount)
            self.accounts.append((account, sorted(known.items()), opening))

    @staticmethod
    def latest(known, day):
        return next((balance for known_day, balance in reversed(known) if known_day <= day), None)

    def at_end_of(self, start):
        found = [(account, self.latest(known, end_of_month(start))) for account, known, _ in self.accounts]
        return [(account, balance) for account, balance in found if balance is not None]

    def change_in(self, start):
        change = 0
        for _, known, opening in self.accounts:
            after = self.latest(known, end_of_month(start))
            before = self.latest(known, start - timedelta(days=1))
            if before is None and opening and opening[0] <= end_of_month(start):
                before = opening[1]
            if after is not None and before is not None:
                change += after - before
        return change
