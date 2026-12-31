from django import forms
from django.contrib import admin

from .models import Account, AccountBalance, Category, CategorySet, Project, Transaction, check_categories

admin.site.register(Account)


@admin.register(AccountBalance)
class AccountBalanceAdmin(admin.ModelAdmin):
    list_display = ["date", "account", "balance"]


class CategoryInline(admin.TabularInline):
    model = Category
    extra = 3
    can_delete = False  # unused ones can be deleted on their own page


@admin.register(CategorySet)
class CategorySetAdmin(admin.ModelAdmin):
    """A set with its categories on one page."""

    inlines = [CategoryInline]


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ["name", "description", "major_category", "category_set", "automatic_for", "collapsible", "active"]
    list_filter = ["major_category", "category_set", "active"]
    actions = None  # the bulk delete would skip the check below

    def has_delete_permission(self, request, obj=None):
        # projects and transactions would silently lose the category; it can be switched off instead
        return super().has_delete_permission(request, obj) and not (obj and obj.in_use)


class CategorizedForm(forms.ModelForm):
    class Meta:
        widgets = {"categories": forms.CheckboxSelectMultiple}

    def clean(self):
        data = super().clean()
        project = data.get("project")
        major = data.get("major_category") or (project.major_category if project else "")
        if "categories" in data:
            check_categories(data["categories"].select_related("category_set"), major)
        return data


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    form = CategorizedForm
    list_display = ["name", "tag", "major_category", "category_names", "active"]

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("categories__category_set")

    @admin.display(description="Kategorien")
    def category_names(self, project):
        return ", ".join(str(category) for category in project.categories.all())


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    form = CategorizedForm
    list_display = ["date", "sender", "recipient", "amount", "purpose", "description", "major_name", "transfer", "category_names", "project"]
    list_filter = ["account", "major_category", "transfer", "categories", "project"]
    list_select_related = ["project"]
    search_fields = ["sender", "recipient", "purpose", "description"]
    date_hierarchy = "date"
    raw_id_fields = ["profile", "trainer_invoice", "split_from"]

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("categories__category_set", "project__categories__category_set")

    @admin.display(description="Bereich")
    def major_name(self, transaction):
        return transaction.major_label

    @admin.display(description="Kategorien")
    def category_names(self, transaction):
        return ", ".join(str(category) for category in transaction.effective_categories)
