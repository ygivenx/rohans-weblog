from django.db import migrations


def retire(apps, schema_editor):
    # Preserve past issues, their revisions and mirrored feed cards for staff.
    apps.get_model("blog", "Series").objects.using(
        schema_editor.connection.alias
    ).filter(slug="github-weekly").update(is_active=False)


class Migration(migrations.Migration):
    dependencies = [("blog", "0014_github_trending_mentions")]
    # An already inactive archive must stay inactive on rollback.
    operations = [migrations.RunPython(retire, migrations.RunPython.noop)]
