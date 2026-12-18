from django.db import migrations


def populate(apps, schema_editor):
    from blog.github_index import mention_rows

    alias = schema_editor.connection.alias
    editions = (
        apps.get_model("blog", "Digest")
        .objects.using(alias)
        .filter(series__slug="github-trending", status="published")
    )
    Mention = apps.get_model("blog", "GitHubMention")
    for edition in editions.only("pk", "payload_json", "body_md").iterator():
        Mention.objects.using(alias).bulk_create(
            [
                Mention(digest_id=edition.pk, **row)
                for row in mention_rows(edition.payload_json, edition.body_md)
            ],
            ignore_conflicts=True,
        )


def clear(apps, schema_editor):
    apps.get_model("blog", "GitHubMention").objects.using(
        schema_editor.connection.alias
    ).filter(digest__series__slug="github-trending").delete()


class Migration(migrations.Migration):
    dependencies = [("blog", "0013_github_weekly_index")]
    operations = [migrations.RunPython(populate, clear)]
