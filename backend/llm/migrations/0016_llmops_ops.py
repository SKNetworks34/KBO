from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("llm", "0015_merge_attachment_and_highlight")]

    operations = [
        migrations.CreateModel(
            name="LlmopsAlertRule",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=80)),
                ("metric", models.CharField(choices=[
                    ("hourly_cost", "시간당 비용"), ("p95_latency", "p95 지연"), ("error_rate", "오류율"),
                    ("thumbs_down_rate", "아쉬워요 비율"), ("jev_reject_rate", "JEV 거절률"),
                ], max_length=32)),
                ("period_hours", models.PositiveIntegerField(default=1)),
                ("threshold", models.FloatField()),
                ("webhook_url", models.CharField(max_length=500)),
                ("cooldown_minutes", models.PositiveIntegerField(default=60)),
                ("enabled", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.CreateModel(
            name="LlmopsAlertEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("fired_at", models.DateTimeField(auto_now_add=True)),
                ("metric_value", models.FloatField(null=True)),
                ("ok", models.BooleanField(default=False)),
                ("status_code", models.IntegerField(null=True)),
                ("detail", models.CharField(blank=True, max_length=240)),
                ("rule", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="events", to="llm.llmopsalertrule")),
            ],
            options={
                "ordering": ["-fired_at", "-id"],
                "indexes": [models.Index(fields=["rule", "fired_at"], name="llmops_alert_rule_fired")],
            },
        ),
        migrations.CreateModel(
            name="LlmopsTopicCache",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("period_from", models.DateTimeField()),
                ("period_to", models.DateTimeField()),
                ("limit", models.PositiveIntegerField()),
                ("method", models.CharField(max_length=16)),
                ("payload", models.JSONField(default=dict)),
                ("embed_count", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("period_from", "period_to", "limit", "method"), name="llmops_topic_cache_unique")],
            },
        ),
    ]
