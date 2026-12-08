from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("events", "0003_event_check_in_early_minutes_event_end_time_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="event",
            name="address",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="event",
            name="auto_activate",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="event",
            name="city",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="event",
            name="event_type",
            field=models.CharField(blank=True, default="Workshop", max_length=100),
        ),
        migrations.AddField(
            model_name="event",
            name="registration_status",
            field=models.CharField(blank=True, default="Open", max_length=50),
        ),
        migrations.AddField(
            model_name="event",
            name="unlimited_attendees",
            field=models.BooleanField(default=False),
        ),
    ]
