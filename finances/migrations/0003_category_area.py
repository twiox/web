from django.db import migrations, models

AREAS = [
    ("ideell", "Ideeller Bereich"),
    ("zweckbetrieb", "Zweckbetrieb"),
    ("wirtschaftlich", "Wirtschaftlicher Geschäftsbetrieb"),
    ("vermoegen", "Vermögensverwaltung"),
]


def area_of_projects(apps, schema_editor):
    """Existing categories start in the Ideeller Bereich; the ones of a project get its area."""
    Category = apps.get_model("finances", "Category")
    for category in Category.objects.filter(automatic_for=None):
        project = category.projects.exclude(major_category="").first()
        if project:
            category.major_category = project.major_category
            category.save()


class Migration(migrations.Migration):

    dependencies = [("finances", "0002_description_and_bundled")]

    operations = [
        migrations.RemoveConstraint(model_name="category", name="unique_category_name"),
        migrations.AddField(
            model_name="category",
            name="description",
            field=models.CharField(blank=True, max_length=200, verbose_name="Beschreibung"),
        ),
        migrations.AddField(
            model_name="category",
            name="major_category",
            field=models.CharField(choices=AREAS, default="ideell", max_length=20, verbose_name="Bereich"),
            preserve_default=False,
        ),
        migrations.AlterField(
            model_name="category",
            name="name",
            field=models.CharField(max_length=150, verbose_name="Kürzel"),
        ),
        migrations.RunPython(area_of_projects, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="category",
            constraint=models.UniqueConstraint(fields=("category_set", "major_category", "name"), name="unique_category_name"),
        ),
    ]
