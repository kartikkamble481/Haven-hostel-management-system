import logging
from datetime import timedelta
from smtplib import SMTPException

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone


logger = logging.getLogger(__name__)


def _send_email(recipient, subject, body):
    if not recipient or not settings.EMAIL_HOST or not settings.DEFAULT_FROM_EMAIL:
        logger.warning(
            "Hostel email was not sent; configure EMAIL_HOST, DEFAULT_FROM_EMAIL, and the recipient."
        )
        return False

    try:
        return send_mail(
            subject,
            body,
            settings.DEFAULT_FROM_EMAIL,
            [recipient],
            fail_silently=False,
        ) == 1
    except (OSError, SMTPException):
        logger.exception("Hostel email delivery failed.")
        return False


def send_admin_payment_alert(payment):
    booking = payment.booking
    payment_type = "renewal" if payment.is_renewal else "new booking"
    body = (
        f"A student submitted a hostel UPI {payment_type} payment for verification.\n\n"
        f"Student: {booking.name} ({booking.student_id})\n"
        f"Email: {booking.email}\n"
        f"Phone: {booking.phone}\n"
        f"Room: {booking.room.number}\n"
        f"Plan: {payment.plan_months} months ({payment.discount_percent}% discount)\n"
        f"Plan total: INR {payment.amount}\n"
        f"Payment option: {payment.payment_percent}% now\n"
        f"Amount submitted for verification: INR {payment.amount_paid}\n"
        f"Balance due: INR {payment.outstanding_balance}\n"
        f"UPI reference: {payment.transaction_reference}\n\n"
        "Review the payment in the Django admin under Hostel > Booking payments."
    )
    return _send_email(
        settings.HOSTEL_ADMIN_EMAIL,
        f"Hostel {payment_type} payment needs verification — Room {booking.room.number}",
        body,
    )


def send_student_payment_receipt(payment):
    booking = payment.booking
    verified_at = payment.verified_at or timezone.now()
    receipt_details = (
        f"Student ID: {booking.student_id}\n"
        f"Room: {booking.room.number}\n"
        f"Stay plan: {payment.plan_months} months\n"
        f"Discount: {payment.discount_percent}%\n"
        f"Plan total: INR {payment.amount}\n"
        f"Amount paid now: INR {payment.amount_paid}\n"
        f"Remaining balance: INR {payment.outstanding_balance}\n"
        f"UPI reference: {payment.transaction_reference}\n"
        f"Verified on: {timezone.localtime(verified_at):%d %b %Y}\n"
        f"Payment status: {settings.HOSTEL_SITE_URL}/payment-status/{payment.public_token}/\n"
    )
    if payment.is_renewal:
        checkout_message = (
            f"Your updated checkout date is {payment.checkout_date:%d %b %Y}."
            if payment.checkout_date
            else "Your updated checkout date is shown in your payment status page."
        )
        stay_message = f"\n{checkout_message}"
    else:
        visit_by = timezone.localtime(verified_at).date() + timedelta(days=7)
        checkout_message = (
            f"\nYour planned checkout date is {payment.checkout_date:%d %b %Y}."
            if payment.checkout_date
            else ""
        )
        stay_message = (
            f"\nPlease visit the hostel to complete your check-in by {visit_by:%d %b %Y}."
            f"{checkout_message}"
        )
    body = (
        f"Hello {booking.name},\n\n"
        "Your hostel payment has been verified. Keep this message as your payment receipt.\n\n"
        f"{receipt_details}{stay_message}"
    )
    return _send_email(
        booking.email,
        f"Hostel payment receipt — Room {booking.room.number}",
        body,
    )


def send_admin_checkout_reminder(resident):
    body = (
        "A resident's paid stay is due to end within seven days.\n\n"
        f"Student: {resident.name} ({resident.student_id})\n"
        f"Email: {resident.email or 'Not provided'}\n"
        f"Phone: {resident.phone or 'Not provided'}\n"
        f"Room: {resident.room.number if resident.room else 'Unassigned'}\n"
        f"Plan: {resident.plan_months or 'Not recorded'} months\n"
        f"Checkout date: {resident.checkout_date:%d %b %Y}\n"
        f"Student decision: {resident.get_departure_intent_display() or 'No response yet'}\n\n"
        "Review the resident in Django admin. Residents are not automatically checked out."
    )
    return _send_email(
        settings.HOSTEL_ADMIN_EMAIL,
        f"Hostel checkout reminder — {resident.name} ({resident.student_id})",
        body,
    )