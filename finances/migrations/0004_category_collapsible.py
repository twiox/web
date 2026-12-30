from django.db import migrations, models


def collapse_automatic(apps, schema_editor):
    """Until now these were always bundled, without the switch."""
    apps.get_model("finances", "Category").objects.filter(automatic_for__isnull=False).update(collapsible=True)


class Migration(migrations.Migration):

    dependencies = [("finances", "0003_category_area")]

    operations = [
        migrations.RenameField("category", "bundled", "collapsible"),
        migrations.AlterField(
            "category", "collapsible",
            models.BooleanField(default=False, help_text="In der Übersicht eine Zeile pro Monat, die sich aufklappen lässt.", verbose_name="Zusammenklappbar"),
        ),
        migrations.RunPython(collapse_automatic, migrations.RunPython.noop),
    ]
