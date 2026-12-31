from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from members.models import Event, Profile, Trainer
from public.models import PublicEvent
from trainer.models import TrainingSessionInvoice

from .importer import COLUMNS, FileError, make_plan, read_file, save_plan, update_balances
from .models import Account, AccountBalance, Category, CategorySet, MajorCategory, Project, Transaction, check_categories
from .overview import Sums, make_overview


class CategoryTests(TestCase):
    def setUp(self):
        tax, sport = CategorySet.objects.create(name="Finanzamt"), CategorySet.objects.create(name="Sportbund")
        zweckbetrieb = {"major_category": MajorCategory.ZWECKBETRIEB}
        self.workshops, self.jams = tax.categories.create(name="Workshops", **zweckbetrieb), tax.categories.create(name="Jams", **zweckbetrieb)
        self.sport = sport.categories.create(name="Veranstaltungen", **zweckbetrieb)
        self.sales = tax.categories.create(name="Verkauf", major_category=MajorCategory.WIRTSCHAFTLICH)
        self.project = Project.objects.create(name="Jam", tag="JAM-26", major_category=MajorCategory.ZWECKBETRIEB)
        self.project.categories.set([self.workshops, self.sport])
        self.account = Account.objects.create(name="Konto")

    def create(self, categories=(), **kwargs):
        created = Transaction.objects.create(account=self.account, date=date(2026, 11, 1), amount=1, balance_after=1, **kwargs)
        created.categories.set(categories)
        return Transaction.objects.with_major().get(pk=created.pk)

    def check(self, transaction, major, categories):
        self.assertEqual((transaction.major, transaction.effective_major), (major, major))
        self.assertEqual(transaction.effective_categories, categories)

    def test_inherits_from_project(self):
        self.check(self.create(project=self.project), MajorCategory.ZWECKBETRIEB, [self.workshops, self.sport])

    def test_own_categories_win_per_set(self):
        self.check(self.create([self.jams], project=self.project), MajorCategory.ZWECKBETRIEB, [self.jams, self.sport])

    def test_own_area_drops_the_projects_categories(self):
        transaction = self.create([self.sales], project=self.project, major_category=MajorCategory.WIRTSCHAFTLICH)
        self.check(transaction, MajorCategory.WIRTSCHAFTLICH, [self.sales])

    def test_unsorted(self):
        self.check(self.create(), "", [])

    def test_allowed_categories(self):
        check_categories([self.workshops, self.sport], MajorCategory.ZWECKBETRIEB)
        for categories, major in [([self.workshops, self.jams], "zweckbetrieb"), ([self.workshops], "ideell"), ([self.workshops], "")]:
            with self.subTest(major), self.assertRaises(ValidationError):
                check_categories(categories, major)

    def test_area_of_a_used_category_is_fixed(self):
        self.workshops.major_category = self.jams.major_category = MajorCategory.IDEELL
        self.jams.full_clean()
        with self.assertRaises(ValidationError):
            self.workshops.full_clean()

    def test_tag_is_unique_in_any_case(self):
        with self.assertRaises(ValidationError):
            Project(name="Andere Jam", tag="jam-26").full_clean()


def export(*bookings, start="100.00", account="Konto", iban="DE1"):
    """The bank's CSV, newest first, from (day, amount, purpose, name, mandate reference) oldest first."""
    balance, lines = Decimal(start), []
    for day, amount, purpose, name, mandate in bookings:
        balance += Decimal(amount)
        lines.append(";".join([account, iban, day, name, purpose, amount.replace(".", ","), "EUR", f"{balance:.2f}".replace(".", ","), mandate]))
    return "\r\n".join([";".join(COLUMNS), *reversed(lines)]) + "\r\n"


def booking(day, amount, purpose="", name="", mandate=""):
    return day, amount, purpose, name, mandate


class ImportTests(TestCase):
    def plan(self, text):
        return make_plan(read_file(text))

    def load(self, text):
        plan = self.plan(text)
        save_plan(plan)
        return plan

    def trainer(self, first_name, last_name):
        user = User.objects.create(username=last_name, first_name=first_name, last_name=last_name)
        return Trainer.objects.create(user=user)

    def invoice(self, trainer, money, paid=datetime(2026, 11, 20)):
        return TrainingSessionInvoice.objects.create(trainer=trainer, total_money=money, date_payed=paid)

    def test_values(self):
        self.load(export(booking("02.11.2026", "-1234.56", "  Miete   Halle ", "Stadt"), booking("03.11.2026", "20.00", name="Max"), start="5000"))
        fee, rent = Transaction.objects.all()
        self.assertEqual((rent.date, rent.amount, rent.purpose), (date(2026, 11, 2), Decimal("-1234.56"), "Miete Halle"))
        self.assertEqual((rent.sender, rent.recipient, fee.sender, fee.recipient), ("Konto", "Stadt", "Max", "Konto"))

    def test_overlapping_files(self):
        first = [booking("02.11.2026", "20.00"), booking("18.11.2026", "-20.80"), booking("18.11.2026", "-20.80")]
        self.load(export(*first))
        # comes in again after a return: same day, amount and balance as an existing one
        plan = self.load(export(*first, booking("18.11.2026", "20.80"), booking("18.11.2026", "-20.80")))
        self.assertEqual((plan.known, len(plan.rows)), (3, 2))
        self.assertEqual(len(self.plan(export(*first)).rows), 0)

    def test_gap_warning(self):
        self.load(export(booking("02.11.2026", "20.00")))
        self.assertEqual(self.plan(export(booking("05.12.2026", "5.00"), start="120")).warnings, [])
        self.assertEqual(len(self.plan(export(booking("05.12.2026", "5.00"), start="150")).warnings), 1)
        self.assertEqual(self.plan(export(booking("05.10.2026", "5.00"), start="95")).warnings, [])
        self.assertEqual(len(self.plan(export(booking("05.10.2026", "5.00"), start="10")).warnings), 1)

    def test_rejected_files(self):
        good = export(booking("02.11.2026", "20.00"), booking("03.11.2026", "20.00"), booking("04.11.2026", "20.00"))
        lines = good.splitlines()
        two_accounts = good + export(booking("02.11.2026", "20.00"), iban="DE2").splitlines()[1]
        for text in ["", "a;b\n1;2", lines[0], "\n".join([lines[0], lines[1], lines[3]]), good.replace("03.11.2026", "x"),
                     good.replace("EUR", "USD"), good.replace("20,00", "NaN"), lines[0] + "\nKonto;DE1", two_accounts]:
            with self.subTest(text), self.assertRaises(FileError):
                read_file(text)

    def test_balances(self):
        self.load(export(booking("02.10.2026", "20.00"), booking("30.11.2026", "5.00"), booking("30.11.2026", "-8.00"), booking("02.12.2026", "1.00")))
        account = Account.objects.get()
        account.balances.all().delete()
        update_balances(account, today=date(2026, 12, 15))
        self.assertEqual(
            list(account.balances.values_list("date", "balance")),
            [(date(2026, 11, 30), Decimal("117.00")), (date(2026, 10, 31), Decimal("120.00"))],
        )

    def test_membership_fee(self):
        category = CategorySet.objects.create(name="Set").categories.create(name="Beitrag", major_category="ideell", automatic_for=Category.MEMBERSHIP_FEE)
        user = User.objects.create(username="m")
        profile, _ = Profile.objects.update_or_create(user=user, defaults={"mandatsref": "12-34-5"})
        self.load(export(booking("02.11.2026", "20.00", mandate="12-34-5"), booking("03.11.2026", "20.00", mandate="9-9-9"), booking("04.11.2026", "20.00")))
        without, unknown, fee = Transaction.objects.all()
        self.assertEqual((fee.profile, fee.major, fee.effective_categories), (profile, MajorCategory.IDEELL, [category]))
        for transaction in (without, unknown):
            self.assertEqual((transaction.profile, transaction.major, transaction.effective_categories), (None, "", []))

    def test_trainer_fees(self):
        anna, ben = self.trainer("Anna", "Alt"), self.trainer("Ben", "Berg")
        of_anna, of_ben = self.invoice(anna, 20.8), self.invoice(ben, 20.8)
        self.invoice(anna, 50, paid=datetime(2026, 5, 1))
        plan = self.load(export(
            booking("18.11.2026", "-20.80", "TAE 10/2026", "Berg, Ben"),
            booking("18.11.2026", "-20.80", "TAE 10/2026", "Anna Alt"),
            booking("18.11.2026", "-50.00", "TAE 10/2026", "Anna Alt"),  # paid too long ago
            booking("18.11.2026", "-20.80", "Einkauf", "Anna Alt"),
            start="500",
        ))
        self.assertEqual([row.transaction.trainer_invoice for row in plan.rows], [of_ben, of_anna, None, None])
        self.assertEqual([row.assigned for row in plan.rows], [True, True, False, False])

    def test_project(self):
        project = Project.objects.create(name="Brno", tag="2026-11.Brno", major_category=MajorCategory.ZWECKBETRIEB)
        plan = self.load(export(booking("02.11.2026", "20.00", "2026-11.brno Teilnahme"), booking("02.11.2026", "20.00", "Fahrt 2026-11.Brno"), booking("02.11.2026", "20.00", "2026-11_Brno")))
        self.assertEqual([row.transaction.project for row in plan.rows], [project, None, project])

    def test_page(self):
        url, text = reverse("finance_import"), export(booking("02.11.2026", "20.00", "Übernachtung"))
        member = User.objects.create(username="member")
        self.client.force_login(member)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        response = self.client.post(url, {"file": SimpleUploadedFile("a.csv", text.encode("utf-8-sig"))})
        self.assertContains(response, "Übernachtung")
        self.assertEqual(Transaction.objects.count(), 0)
        for _ in range(2):  # sending it twice does not import twice
            self.assertRedirects(self.client.post(url, {"confirm": response.context["confirm"]}), reverse("finance_index"))
            self.assertEqual(Transaction.objects.count(), 1)
        self.client.post(url, {"confirm": response.context["confirm"] + "x"})
        self.assertContains(self.client.post(url, {"file": SimpleUploadedFile("a.csv", b"x")}), "fehlen Spalten")
        self.assertEqual(Transaction.objects.count(), 1)


class OverviewTests(TestCase):
    def setUp(self):
        self.tax = CategorySet.objects.create(name="AfS")
        self.fee = self.tax.categories.create(name="mb", major_category="ideell", automatic_for=Category.MEMBERSHIP_FEE, collapsible=True)
        self.honorary = self.tax.categories.create(name="ib_sos2", major_category="ideell", collapsible=True)
        save_plan(make_plan(read_file(export(
            booking("30.10.2026", "10.00", "Oktober"), booking("02.11.2026", "20.00"), booking("03.11.2026", "10.00"),
            booking("04.11.2026", "-5.00", "Miete"), booking("05.11.2026", "-20.00"), booking("06.11.2026", "-10.00", "langer Zweck"),
        ))))
        transactions = Transaction.objects.order_by("pk")
        for transaction, category in zip(transactions, [None, self.fee, self.fee, None, self.honorary, self.honorary]):
            transaction.major_category = MajorCategory.IDEELL
            transaction.save()
            transaction.categories.set([category] if category else [])
        self.rent = transactions[3]

    def november(self):
        return make_overview(2026)["months"][-1]

    def test_lines_and_sums(self):
        Transaction.objects.filter(pk=self.rent.pk).update(description="Halle")
        month = self.november()
        lines = [row[0][1] for row in month.rows]
        self.assertEqual(
            [(line.label, line.amount, line.count, line.categories) for line in lines],
            [("Mitgliedsbeiträge", 30, 2, ["mb"]), ("ib_sos2", -30, 2, ["ib_sos2"]), ("Halle", -5, 1, [""])],
        )
        self.assertEqual([amounts[0][1] for _, amounts in month.sums], [-35, 30, -5])
        self.assertEqual((month.booked, month.change, month.correct, month.assets), (-5, -5, True, 105))

    def test_unsorted(self):
        Transaction.objects.filter(pk=self.rent.pk).update(major_category="")
        month = self.november()
        self.assertEqual((month.open, month.booked, month.change, month.correct), (1, 0, -5, False))
        self.assertEqual(make_overview(2026)["unsorted"], [self.rent])

    def test_missing_transactions_are_noticed(self):
        self.rent.delete()
        self.assertFalse(self.november().correct)

    def test_account_with_manual_balances(self):
        savings = Account.objects.create(name="Tagesgeld")
        AccountBalance.objects.create(account=savings, date=date(2026, 10, 31), balance=1000)
        month = self.november()
        self.assertEqual((month.assets, month.change, month.correct), (1105, -5, True))

    def test_page(self):
        self.client.force_login(User.objects.create(username="member"))
        self.assertEqual(self.client.get(reverse("finance_index")).status_code, 403)
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        self.assertContains(self.client.get(reverse("finance_index")), "Korrekt")
        self.assertEqual(self.client.get(reverse("finance_year", args=[2020])).status_code, 404)
        self.assertContains(self.client.get(reverse("chairman_index")), reverse("finance_index"))
        Transaction.objects.all().delete()
        self.assertContains(self.client.get(reverse("finance_index")), "Noch keine Buchungen")

    def test_quick_sort(self):
        Transaction.objects.filter(pk=self.rent.pk).update(major_category="")
        url = reverse("finance_transaction_area", args=[self.rent.pk])
        self.client.force_login(User.objects.create(username="member"))
        self.assertEqual(self.client.post(url, {"area": "ideell"}).status_code, 403)
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        self.assertEqual(self.client.post(url, {"area": "x"}).status_code, 404)
        for area in ["zweckbetrieb", "ideell"]:  # the first one wins
            response = self.client.post(url, {"area": area})
            self.assertEqual((response.content, response.headers["HX-Trigger"]), (b"", "finance-changed"))
        self.rent.refresh_from_db()
        self.assertEqual(self.rent.major, "zweckbetrieb")
        table = self.client.get(reverse("finance_year", args=[2026]), {"teil": "tabelle"})
        self.assertContains(table, "0 Buchungen ohne Bereich")
        # and back, also if the area comes from a project
        self.rent.major_category = ""
        self.rent.project = Project.objects.create(name="Jam", tag="jam", major_category="ideell")
        self.rent.save()
        self.rent.categories.add(self.honorary)
        self.assertContains(self.client.post(url), "Miete")
        self.rent.refresh_from_db()
        self.assertEqual((self.rent.major, self.rent.project, self.rent.categories.count()), ("", None, 0))

    def test_slow_sort(self):
        rooms = self.tax.categories.create(name="halle", major_category="ideell")
        other_area = self.tax.categories.create(name="kurs", major_category="zweckbetrieb")
        hidden = self.tax.categories.create(name="alt", major_category="ideell", active=False)
        other_set = CategorySet.objects.create(name="LSB").categories.create(name="x", major_category="ideell")
        self.rent.categories.add(other_set)
        url = reverse("finance_transaction_category", args=[self.rent.pk, self.tax.pk])
        self.client.force_login(User.objects.create(username="member"))
        self.assertEqual(self.client.post(url, {"category": rooms.pk}).status_code, 403)
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        for category in [self.honorary, rooms]:
            self.assertContains(self.client.post(url, {"category": category.pk}), "hx-swap-oob")
            self.assertEqual(set(self.rent.categories.all()), {category, other_set})
        for wrong in [other_area.pk, hidden.pk, other_set.pk, "x"]:
            self.assertEqual(self.client.post(url, {"category": wrong}).status_code, 404)
        self.assertEqual(set(self.rent.categories.all()), {rooms, other_set})
        self.client.post(url, {"category": ""})
        self.assertEqual(set(self.rent.categories.all()), {other_set})

    def test_edit_in_the_table(self):
        def url(field):
            return reverse(f"finance_transaction_{field}", args=[self.rent.pk])

        jam = Project.objects.create(name="Jam", tag="jam", major_category="ideell")
        jam.categories.add(self.honorary)
        course = Project.objects.create(name="Kurs", tag="kurs", major_category="zweckbetrieb")
        old = Project.objects.create(name="Alt", tag="alt", active=False)
        self.client.force_login(User.objects.create(username="member"))
        for field in ["description", "receipt", "project"]:
            self.assertEqual(self.client.post(url(field)).status_code, 403)
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        self.assertEqual(self.client.post(url("description"), {"description": "Halle"}).status_code, 204)
        self.assertEqual(self.client.post(url("description"), {"description": "x" * 201}).status_code, 400)
        self.assertContains(self.client.post(url("receipt"), {"invoice_link": "https://cloud.example/f/1"}), "Beleg")
        for wrong in ["javascript:alert(1)", "abc def"]:
            self.assertContains(self.client.post(url("receipt"), {"invoice_link": wrong}), "kein gültiger Link")
        self.rent.refresh_from_db()
        self.assertEqual((self.rent.description, self.rent.invoice_link), ("Halle", "https://cloud.example/f/1"))
        # the project brings its categories
        self.assertContains(self.client.post(url("project"), {"project": jam.pk}), "ib_sos2 (Projekt)")
        for wrong in [old.pk, 0, "x"]:
            self.assertEqual(self.client.post(url("project"), {"project": wrong}).status_code, 404)
        # the area stays, also if it came from the project
        Transaction.objects.filter(pk=self.rent.pk).update(major_category="")
        self.assertNotContains(self.client.post(url("project"), {"project": course.pk}), "(Projekt)")
        self.rent.refresh_from_db()
        self.assertEqual((self.rent.project, self.rent.major), (course, "ideell"))
        self.client.post(url("project"), {"project": ""})
        self.rent.refresh_from_db()
        self.assertEqual((self.rent.project, self.rent.major), (None, "ideell"))
        self.client.post(url("receipt"), {"invoice_link": ""})
        self.client.post(url("description"), {"description": ""})
        self.assertContains(self.client.get(reverse("finance_index")), 'placeholder="Miete"')

    def test_hover_text(self):
        Transaction.objects.filter(pk=self.rent.pk).update(sender="Konto", recipient="Stadt Leipzig")
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        self.assertContains(self.client.get(reverse("finance_index")), 'title="An: Stadt Leipzig\nMiete"')
        fee = Transaction(sender="Max", recipient="Konto", amount=20)
        self.assertEqual((fee.bank_details, Transaction(amount=-1).bank_details), ("Von: Max", ""))

    def test_open_group(self):
        group = self.november().rows[0][0][1].group
        lines = [row[0][1] for row in make_overview(2026, [group])["months"][-1].rows]
        self.assertEqual([(line.amount, line.count, line.in_group) for line in lines], [
            (30, 2, False), (20, 1, True), (10, 1, True), (-30, 2, False), (-5, 1, False),
        ])
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        url = reverse("finance_transaction_category", args=[lines[1].transaction.pk, self.tax.pk])
        self.assertNotContains(self.client.get(reverse("finance_index")), url)
        self.assertContains(self.client.get(reverse("finance_index"), {"teil": "tabelle", "offen": group}), url)

    def test_category_sums(self):
        ideell = make_overview(2026)["areas"][0].tables[0]
        self.assertEqual([(category.name, sums.income, sums.costs) for category, sums in ideell.rows], [("ib_sos2", 0, -30), ("mb", 30, 0)])
        self.assertEqual((ideell.without, ideell.total), (Sums(10, -5), Sums(40, -35)))

    def test_transfer(self):
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        url = reverse("finance_transaction_area", args=[self.rent.pk])
        project = Project.objects.create(name="Jam", tag="jam")
        Transaction.objects.filter(pk=self.rent.pk).update(major_category="", project=project)
        self.client.post(url, {"area": "umbuchung"})
        overview = make_overview(2026)
        month = overview["months"][-1]
        # no income or costs, but the balances still fit
        self.assertEqual((month.transfers, month.open, month.booked, month.change, month.correct), ([self.rent], 0, 0, 0, True))
        self.assertEqual((overview["unsorted"], overview["summary"]["total"], overview["summary"]["projects"]), ([], Sums(40, -30), []))
        self.assertContains(self.client.get(reverse("finance_index")), "Umbuchungen")
        self.assertEqual(self.client.get(reverse("finance_projects")).context["projects"][0].count, 0)
        # also between two accounts of the club: with a transaction list, or with balances from the admin
        savings = Account.objects.create(name="Tagesgeld")
        for day, balance in [(date(2026, 10, 31), 1000), (date(2026, 11, 30), 1005)]:
            AccountBalance.objects.create(account=savings, date=day, balance=balance)
        self.assertTrue(self.november().correct)
        Transaction.objects.create(account=savings, date=date(2026, 11, 4), amount=5, balance_after=1005, transfer=True)
        self.assertTrue(self.november().correct)
        self.client.post(url)
        self.assertEqual(make_overview(2026)["unsorted"], [self.rent])

    def test_split(self):
        bank = self.tax.categories.create(name="bank", major_category="vermoegen")
        self.rent.categories.add(self.honorary)
        url = reverse("finance_transaction_split", args=[self.rent.pk])
        self.client.force_login(User.objects.create(username="member"))
        self.assertEqual(self.client.post(url, {"amount": "1"}).status_code, 403)
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        self.assertContains(self.client.get(url), "-5,00")
        for wrong in ["", "0", "5", "-5,00", "7", "x", "1.5", "1,234"]:
            self.assertContains(self.client.post(url, {"amount": wrong}), "form_error")
        self.assertFalse(self.rent.parts.exists())
        response = self.client.post(url, {"amount": "1,50", "description": "Gebühr"})
        self.assertContains(response, "Gebühr")
        rest, part = self.rent.parts.order_by("pk")
        self.assertEqual((rest.amount, rest.major, list(rest.categories.all())), (Decimal("-3.50"), "ideell", [self.honorary]))
        self.assertEqual((part.amount, part.major, part.bank_details), (Decimal("-1.50"), "", "Teil von -5,00 €\nMiete"))
        # only the parts count
        self.client.post(reverse("finance_transaction_area", args=[part.pk]), {"area": "vermoegen"})
        self.client.post(reverse("finance_transaction_category", args=[part.pk, self.tax.pk]), {"category": bank.pk})
        overview = make_overview(2026)
        self.assertEqual(overview["summary"]["total"], Sums(40, -35))
        self.assertEqual(overview["summary"]["areas"][3][1], Sums(0, Decimal("-1.50")))
        self.assertEqual((overview["months"][-1].correct, overview["months"][-1].balances[0][1]), (True, 105))
        # the file is still known, and the split transaction can't be sorted any more
        plan = make_plan(read_file(export(
            booking("30.10.2026", "10.00", "Oktober"), booking("02.11.2026", "20.00"), booking("03.11.2026", "10.00"),
            booking("04.11.2026", "-5.00", "Miete"), booking("05.11.2026", "-20.00"), booking("06.11.2026", "-10.00", "langer Zweck"),
            booking("07.11.2026", "-1.00"),
        )))
        self.assertEqual((plan.known, len(plan.rows), plan.warnings), (6, 1, []))
        self.assertEqual(self.client.post(url, {"amount": "1"}).status_code, 404)
        # a part can be split again, also with the other sign
        self.client.post(reverse("finance_transaction_split", args=[rest.pk]), {"amount": "+2"})
        self.assertEqual(sorted(self.rent.parts.values_list("amount", flat=True)), [Decimal("-5.50"), Decimal("-1.50"), Decimal(2)])
        month = self.november()
        self.assertEqual((month.open, month.booked, month.change), (1, -7, -5))  # the new part has no area yet
        self.client.post(reverse("finance_transaction_split", args=[part.pk]), {"join": "1"})
        self.assertEqual((Transaction.objects.count(), self.november().booked), (6, -5))

    def test_split_in_a_project(self):
        project = Project.objects.create(name="Jam", tag="jam", major_category="ideell")
        Transaction.objects.filter(pk=self.rent.pk).update(project=project)
        self.rent.refresh_from_db()
        self.rent.split(Decimal(-1))
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        listed = self.client.get(reverse("finance_projects")).context["projects"][0]
        self.assertEqual((listed.balance, listed.count), (-4, 1))

    def test_summary(self):
        project = Project.objects.create(name="Jam", tag="jam")
        Transaction.objects.filter(pk=self.rent.pk).update(project=project)
        summary = make_overview(2026)["summary"]
        account = Account.objects.get(name="Konto")
        self.assertEqual([sums for _, sums in summary["areas"]], [Sums(40, -35), Sums(), Sums(), Sums()])
        self.assertEqual((summary["total"], summary["accounts"], summary["assets"]), (Sums(40, -35), [(account, 100, 105)], None))
        self.assertEqual(summary["projects"], [(project, Sums(0, -5))])
        savings = Account.objects.create(name="Tagesgeld")
        AccountBalance.objects.create(account=savings, date=date(2025, 12, 31), balance=1000)
        self.assertEqual(make_overview(2026)["summary"]["assets"], (1100, 1105))
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        self.assertContains(self.client.get(reverse("finance_index"), {"teil": "tabelle"}), 'id="year_summary"')

    def test_category_page(self):
        url = reverse("finance_categories", args=[2026, self.tax.pk, "zweckbetrieb"])
        self.client.force_login(User.objects.create(username="member"))
        self.assertEqual(self.client.post(url, {"name": "x"}).status_code, 403)
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        self.assertContains(self.client.post(url, {"name": "kur", "description": "Kurse"}), "Kurse")
        category = Category.objects.get(name="kur")
        self.assertEqual((category.major_category, category.active), ("zweckbetrieb", True))
        self.assertContains(self.client.post(url, {"name": "kur"}), "form_error")  # there already
        self.assertContains(self.client.post(url, {"name": ""}), "form_error")
        self.assertContains(self.client.get(url, {"bearbeiten": category.pk}), 'name="category"')
        self.client.post(url, {"category": category.pk, "name": "kurs", "collapsible": "on"})
        category.refresh_from_db()
        self.assertEqual((category.name, category.collapsible, category.active), ("kurs", True, False))
        self.client.post(url, {"delete": category.pk, "name": ""})
        self.assertFalse(Category.objects.filter(name="kurs").exists())
        # used, and only reached through its own area
        ideell = reverse("finance_categories", args=[2026, self.tax.pk, "ideell"])
        self.assertContains(self.client.post(ideell, {"delete": self.fee.pk}), "wird schon verwendet")
        self.assertEqual(self.client.post(url, {"delete": self.fee.pk}).status_code, 404)
        response = self.client.post(ideell, {"category": self.fee.pk, "name": "Mitglieder", "automatic_for": "trainer_fee", "active": "on"})
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertContains(self.client.post(ideell, {"category": self.honorary.pk, "name": "x", "automatic_for": "trainer_fee"}), "form_error")

    def test_new_set(self):
        self.client.force_login(User.objects.create(username="board", is_superuser=True))
        for name in ["LSB", "LSB", ""]:
            self.client.post(reverse("finance_category_set_create", args=[2026]), {"name": name})
        self.assertEqual(CategorySet.objects.filter(name="LSB").count(), 1)
        self.assertEqual(len(make_overview(2026)["areas"][0].tables), 2)


class ProjectTests(TestCase):
    def setUp(self):
        self.board = User.objects.create(username="board", is_superuser=True)
        self.client.force_login(self.board)

    def event(self, title="Jam in Halle", **kwargs):
        return Event.objects.create(title=title, start_date=datetime(2026, 11, 7), **kwargs)

    def test_event_gets_a_project(self):
        event = self.event()
        self.assertEqual((event.project.name, event.project.tag), ("Jam in Halle", "2026-11.Jam-in-Halle"))
        # it stays as it is when the event changes
        event.title, event.start_date = "Jam", datetime(2026, 12, 1)
        event.save()
        self.assertEqual(Project.objects.get().tag, "2026-11.Jam-in-Halle")

    def test_event_tags(self):
        for title, tag in [
            ("Workshop: Über Mauern & Zäune!", "2026-11.Workshop-Ueber-Mauern-Zaeune"), ("jam in halle", "2026-11.jam-in-halle"),
            ("Jam in Halle", "2026-11.Jam-in-Halle-2"), ("Jam in Halle", "2026-11.Jam-in-Halle-3"), ("???", "2026-11.Event"),
            ("x" * 100, "2026-11." + "x" * 32), ("x" * 100, "2026-11." + "x" * 29 + "-2"),
        ]:
            with self.subTest(title):
                project = self.event(title).project
                self.assertEqual(project.tag, tag)
                project.full_clean()

    def test_public_event_shares_it(self):
        public = PublicEvent.objects.create(title="Jam")
        self.assertIsNone(public.project)
        event = self.event(public_event=public)
        public.refresh_from_db()
        self.assertEqual(public.project, event.project)
        self.assertEqual(event.project.linked_events, [event])
        # and the other way round
        project = Project.objects.create(name="Alt", tag="alt")
        self.assertEqual(self.event(public_event=PublicEvent.objects.create(title="B", project=project)).project, project)

    def test_event_page(self):
        data = {"title": "Jam", "costs": "0", "place": "Leipzig", "start_date": "2026-11-07", "end_date": "2026-11-07", "deadline": "2026-11-01"}
        self.assertNotContains(self.client.get(reverse("event_create")), "Finanzen")
        self.client.post(reverse("event_create"), data)
        self.assertEqual(Event.objects.get().project.tag, "2026-11.Jam")

    def test_pages(self):
        tax = CategorySet.objects.create(name="AfS")
        course = tax.categories.create(name="kurs", major_category="zweckbetrieb")
        fee = tax.categories.create(name="mb", major_category="ideell")
        create, name = reverse("finance_project_create"), f"set_{tax.pk}"
        data = {"name": "Matten", "tag": "2026-11.Matten", "major_category": "zweckbetrieb", "active": "on", name: course.pk}
        self.assertContains(self.client.post(create, {**data, name: fee.pk}), "gehört zum Bereich")
        self.assertContains(self.client.post(create, {**data, "tag": "neue Matten"}), "keine Leerzeichen")
        self.assertEqual(Project.objects.count(), 0)
        self.client.post(create, data)
        project = Project.objects.get()
        self.assertEqual((project.major_category, list(project.categories.all())), ("zweckbetrieb", [course]))
        self.assertContains(self.client.post(create, {**data, "tag": "2026-11_matten"}), "gibt es schon")  # _ becomes a dot
        edit = reverse("finance_project_edit", args=[project.pk])
        self.assertContains(self.client.get(edit), f'<option value="{course.pk}" selected>')
        self.client.post(edit, {**data, name: "", "major_category": ""})
        project.refresh_from_db()
        self.assertEqual((project.major_category, project.categories.count()), ("", 0))
        self.assertContains(self.client.get(reverse("finance_projects")), "Noch kein Bereich")
        # only unused ones can be deleted
        of_event = self.event().project
        for pk in [project.pk, of_event.pk]:
            self.client.post(reverse("finance_project_edit", args=[pk]), {"delete": ""})
        self.assertEqual(Project.objects.get(), of_event)
        self.client.force_login(User.objects.create(username="member"))
        for url in [reverse("finance_projects"), create, reverse("finance_project_edit", args=[of_event.pk])]:
            self.assertEqual(self.client.get(url).status_code, 403)
