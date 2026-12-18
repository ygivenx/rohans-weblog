from django.db import migrations


def enable_dagu_auto_publish(apps, schema_editor):
    Series = apps.get_model("blog", "Series").objects.using(
        schema_editor.connection.alias
    )
    Series.filter(slug__in=["github-trending", "medical-weekly"]).update(
        auto_publish=True
    )


class Migration(migrations.Migration):
    dependencies = [("blog", "0016_disable_auto_publish_for_curated_series")]
    operations = [
        migrations.RunPython(enable_dagu_auto_publish, migrations.RunPython.noop)
    ]
