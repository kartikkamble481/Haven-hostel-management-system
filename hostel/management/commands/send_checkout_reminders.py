from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from hostel.models import Resident
from hostel.notifications import send_admin_checkout_reminder


class Command(BaseCommand):
    help = "Email the hostel admin about residents checking out within seven days."

    def handle(self, *args, **options):
        today = timezone.localdate()
        last_reminder_date = today + timedelta(days=7)
        residents = Resident.objects.filter(
            is_active=True,
            checkout_date__range=(today, last_reminder_date),
            checkout_reminder_sent_at__isnull=True,
        ).select_related("room")
        sent_count = 0

        for resident in residents:
            if not send_admin_checkout_reminder(resident):
                self.stderr.write(
                    self.style.WARNING(
                        f"Reminder not sent for {resident.student_id}; it will be retried."
                    )
                )
                continue

            resident.checkout_reminder_sent_at = timezone.now()
            resident.save(update_fields=["checkout_reminder_sent_at"])
            sent_count += 1

        self.stdout.write(self.style.SUCCESS(f"Sent {sent_count} checkout reminder(s)."))
