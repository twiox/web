from django.db import migrations
from django.db.models import F, Value
from django.db.models.functions import Replace


def use_dots(apps, schema_editor):
    """The bank replaces an underscore in the purpose with a dot."""
    apps.get_model("finances", "Project").objects.filter(tag__contains="_").update(tag=Replace(F("tag"), Value("_"), Value(".")))


class Migration(migrations.Migration):

    dependencies = [("finances", "0006_transaction_transfer")]

    operations = [migrations.RunPython(use_dots, migrations.RunPython.noop)]
