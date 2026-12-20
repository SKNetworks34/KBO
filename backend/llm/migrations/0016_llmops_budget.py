from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("llm", "0015_merge_attachment_and_highlight"),
    ]

    operations = [
        migrations.CreateModel(
            name="LlmopsDailySpend",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("day", models.DateField()),
                ("scope", models.CharField(max_length=64)),
                ("reserved_usd", models.DecimalField(decimal_places=8, default=0, max_digits=12)),
                ("spent_usd", models.DecimalField(decimal_places=8, default=0, max_digits=12)),
            ],
        ),
        migrations.AddConstraint(
            model_name="llmopsdailyspend",
            constraint=models.UniqueConstraint(fields=("day", "scope"), name="llmops_daily_spend_day_scope"),
        ),
    ]
