from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("llm", "0015_merge_attachment_and_highlight"),
    ]

    operations = [
        migrations.CreateModel(
            name="LlmopsEvalConfig",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.CharField(max_length=80, unique=True)),
                ("value", models.JSONField(default=dict)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.CreateModel(
            name="LlmopsReviewLock",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("item_id", models.CharField(max_length=128, unique=True)),
                ("queue_id", models.CharField(max_length=128)),
                ("reviewer", models.CharField(max_length=64)),
                ("expires_at", models.DateTimeField()),
            ],
        ),
    ]
