from django.contrib import admin
from django.contrib import messages
from django.db import transaction
from django.utils import timezone

from .dates import add_calendar_months
from .models import BookingPayment, BookingRequest, HostelSpace, Payment, Resident, Room
from .notifications import send_student_payment_receipt


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = ("number", "room_type", "capacity", "monthly_fee")
    search_fields = ("number",)


@admin.register(HostelSpace)
class HostelSpaceAdmin(admin.ModelAdmin):
    list_display = ("name", "description", "sort_order")
    ordering = ("sort_order",)


@admin.register(BookingRequest)
class BookingRequestAdmin(admin.ModelAdmin):
    list_display = ("name", "student_id", "room", "status", "created_at")
    list_filter = ("status", "room")
    search_fields = ("name", "student_id", "email")


@admin.register(BookingPayment)
class BookingPaymentAdmin(admin.ModelAdmin):
    list_display = (
        "student_name",
        "student_id",
        "room",
        "is_renewal",
        "plan_months",
        "amount",
        "amount_paid",
        "outstanding_balance",
        "checkout_date",
        "transaction_reference",
        "status",
        "submitted_at",
    )
    list_filter = ("status", "plan_months", "submitted_at")
    search_fields = (
        "booking__name",
        "booking__student_id",
        "booking__email",
        "booking__phone",
        "transaction_reference",
    )
    readonly_fields = (
        "booking",
        "public_token",
        "plan_months",
        "discount_percent",
        "regular_amount",
        "amount",
        "payment_percent",
        "amount_paid",
        "balance_paid",
        "balance_paid_on",
        "balance_paid_by",
        "transaction_reference",
        "is_renewal",
        "checkout_date",
        "status",
        "submitted_at",
        "verified_at",
        "verified_by",
    )
    actions = ("verify_selected_payments", "reject_selected_payments")

    @admin.display(description="Student")
    def student_name(self, payment):
        return payment.booking.name

    @admin.display(description="Student ID")
    def student_id(self, payment):
        return payment.booking.student_id

    @admin.display(description="Room")
    def room(self, payment):
        return payment.booking.room

    @admin.action(description="Verify payment and confirm or renew stay")
    def verify_selected_payments(self, request, queryset):
        verified_payments = []
        for payment_id in queryset.values_list("pk", flat=True):
            with transaction.atomic():
                payment = BookingPayment.objects.select_for_update().select_related(
                    "booking",
                    "booking__room",
                ).get(pk=payment_id)
                booking = BookingRequest.objects.select_for_update().get(pk=payment.booking_id)
                room = Room.objects.select_for_update().get(pk=booking.room_id)

                if payment.status != BookingPayment.STATUS_SUBMITTED:
                    self.message_user(
                        request,
                        f"Payment for {booking.name} has already been reviewed.",
                        level=messages.WARNING,
                    )
                    continue
                today = timezone.localdate()
                if payment.is_renewal:
                    if booking.status != BookingRequest.STATUS_APPROVED:
                        self.message_user(
                            request,
                            f"Room request for {booking.name} is not approved; this renewal cannot be applied.",
                            level=messages.ERROR,
                        )
                        continue
                    resident = Resident.objects.select_for_update().filter(
                        student_id__iexact=booking.student_id,
                        is_active=True,
                    ).first()
                    if not resident:
                        self.message_user(
                            request,
                            f"No active resident record was found for {booking.student_id}.",
                            level=messages.ERROR,
                        )
                        continue
                    term_start = max(resident.checkout_date or today, today)
                    payment.checkout_date = add_calendar_months(term_start, payment.plan_months)
                    resident.plan_months = payment.plan_months
                    resident.checkout_date = payment.checkout_date
                    resident.checkout_reminder_sent_at = None
                    resident.departure_intent = ""
                    resident.departure_intent_at = None
                    resident.save(update_fields=[
                        "plan_months",
                        "checkout_date",
                        "checkout_reminder_sent_at",
                        "departure_intent",
                        "departure_intent_at",
                    ])
                else:
                    if booking.status != BookingRequest.STATUS_PENDING:
                        self.message_user(
                            request,
                            f"Room request for {booking.name} is no longer pending.",
                            level=messages.ERROR,
                        )
                        continue
                    if Resident.objects.filter(student_id__iexact=booking.student_id).exists():
                        self.message_user(
                            request,
                            f"Student ID {booking.student_id} already belongs to a resident.",
                            level=messages.ERROR,
                        )
                        continue

                    other_pending = room.booking_requests.filter(
                        status=BookingRequest.STATUS_PENDING,
                    ).exclude(pk=booking.pk).count()
                    if room.capacity - room.occupied_beds - other_pending <= 0:
                        self.message_user(
                            request,
                            f"Room {room.number} no longer has a free bed for {booking.name}.",
                            level=messages.ERROR,
                        )
                        continue

                    payment.checkout_date = add_calendar_months(today, payment.plan_months)
                    Resident.objects.create(
                        name=booking.name,
                        student_id=booking.student_id,
                        email=booking.email,
                        phone=booking.phone,
                        course=booking.course,
                        room=room,
                        check_in=today,
                        plan_months=payment.plan_months,
                        checkout_date=payment.checkout_date,
                    )
                    booking.status = BookingRequest.STATUS_APPROVED
                    booking.save(update_fields=["status"])

                payment.status = BookingPayment.STATUS_VERIFIED
                payment.verified_at = timezone.now()
                payment.verified_by = request.user
                payment.save(update_fields=["status", "verified_at", "verified_by", "checkout_date"])
                verified_payments.append(payment)

        for payment in verified_payments:
            if send_student_payment_receipt(payment):
                self.message_user(
                    request,
                    f"Payment verified and receipt emailed to {payment.booking.email}.",
                    level=messages.SUCCESS,
                )
            else:
                self.message_user(
                    request,
                    f"Payment verified for {payment.booking.name}; configure SMTP to send the student receipt.",
                    level=messages.WARNING,
                )

    @admin.action(description="Reject payment")
    def reject_selected_payments(self, request, queryset):
        rejected_count = 0
        for payment_id in queryset.values_list("pk", flat=True):
            with transaction.atomic():
                payment = BookingPayment.objects.select_for_update().select_related("booking").get(
                    pk=payment_id,
                )
                if payment.status != BookingPayment.STATUS_SUBMITTED:
                    continue
                payment.status = BookingPayment.STATUS_REJECTED
                payment.save(update_fields=["status"])
                booking = BookingRequest.objects.select_for_update().get(pk=payment.booking_id)
                if not payment.is_renewal:
                    booking.status = BookingRequest.STATUS_REJECTED
                    booking.save(update_fields=["status"])
                rejected_count += 1
        self.message_user(
            request,
            f"{rejected_count} payment(s) rejected. Existing approved stays remain active.",
            level=messages.WARNING,
        )

    def has_add_permission(self, request):
        return False


@admin.register(Resident)
class ResidentAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "student_id",
        "room",
        "check_in",
        "plan_months",
        "checkout_date",
        "departure_intent",
        "is_active",
    )
    list_filter = ("is_active", "room")
    search_fields = ("name", "student_id", "email")
    readonly_fields = ("checkout_date", "checkout_reminder_sent_at", "departure_intent_at")

    def save_model(self, request, obj, form, change):
        previous = Resident.objects.get(pk=obj.pk) if change else None
        if obj.plan_months:
            if previous is None and obj.checkout_date is None:
                obj.checkout_date = add_calendar_months(obj.check_in, obj.plan_months)
            elif previous and (previous.plan_months is None or previous.checkout_date is None):
                if obj.checkout_date is None:
                    obj.checkout_date = add_calendar_months(obj.check_in, obj.plan_months)
            elif previous and previous.plan_months:
                original_plan_end = add_calendar_months(previous.check_in, previous.plan_months)
                if (
                    previous.checkout_date == original_plan_end
                    and (obj.check_in != previous.check_in or obj.plan_months != previous.plan_months)
                ):
                    obj.checkout_date = add_calendar_months(obj.check_in, obj.plan_months)
        super().save_model(request, obj, form, change)


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("resident", "amount", "month", "status", "paid_on")
    list_filter = ("status", "month")
    search_fields = ("resident__name", "resident__student_id")
