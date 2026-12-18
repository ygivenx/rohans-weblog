from django.db import migrations


def disable_auto_publish(apps, schema_editor):
    apps.get_model("blog", "Series").objects.using(
        schema_editor.connection.alias
    ).filter(slug__in=["github-trending", "medical-weekly"]).update(auto_publish=False)


class Migration(migrations.Migration):
    dependencies = [("blog", "0015_retire_github_weekly")]
    operations = [migrations.RunPython(disable_auto_publish, migrations.RunPython.noop)]
