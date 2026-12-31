import django.core.validators
import django.db.models.deletion
from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Room",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("number", models.CharField(max_length=12, unique=True)),
                ("room_type", models.CharField(choices=[("single", "Single"), ("double", "Double sharing"), ("triple", "Triple sharing")], default="double", max_length=10)),
                ("capacity", models.PositiveSmallIntegerField(default=2, validators=[django.core.validators.MinValueValidator(1)])),
                ("monthly_fee", models.DecimalField(decimal_places=2, max_digits=9, validators=[django.core.validators.MinValueValidator(0)])),
            ],
            options={"ordering": ["number"]},
        ),
        migrations.CreateModel(
            name="Resident",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120)),
                ("student_id", models.CharField(max_length=24, unique=True)),
                ("email", models.EmailField(blank=True, max_length=254)),
                ("phone", models.CharField(blank=True, max_length=20)),
                ("course", models.CharField(blank=True, max_length=80)),
                ("check_in", models.DateField(default=django.utils.timezone.localdate)),
                ("is_active", models.BooleanField(default=True)),
                ("room", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="residents", to="hostel.room")),
            ],
            options={"ordering": ["name"]},
        ),
        migrations.CreateModel(
            name="Payment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("amount", models.DecimalField(decimal_places=2, max_digits=9, validators=[django.core.validators.MinValueValidator(0)])),
                ("month", models.DateField(help_text="Choose any date in the billing month.")),
                ("paid_on", models.DateField(blank=True, null=True)),
                ("status", models.CharField(choices=[("paid", "Paid"), ("pending", "Pending")], default="paid", max_length=10)),
                ("resident", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="payments", to="hostel.resident")),
            ],
            options={"ordering": ["-month", "-id"]},
        ),
        migrations.AddConstraint(
            model_name="payment",
            constraint=models.UniqueConstraint(fields=("resident", "month"), name="unique_resident_payment_month"),
        ),
    ]
