from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .dates import add_calendar_months
from .forms import PaymentForm, ResidentForm
from .models import BookingPayment, BookingRequest, HostelSpace, Resident, Room
from .payment_utils import amount_for_payment, build_upi_uri, create_upi_payment_uri


class HostelWorkflowTests(TestCase):
    def setUp(self):
        self.user = self.client.login(username="hostel-admin", password="test-password")

    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user(username="hostel-admin", password="test-password")

    def test_full_room_is_not_available_for_new_residents(self):
        room = Room.objects.create(number="T101", capacity=1, monthly_fee="8500.00")
        Resident.objects.create(name="First resident", student_id="STU001", room=room)

        form = ResidentForm(data={
            "name": "Second resident",
            "student_id": "STU002",
            "room": room.pk,
            "check_in": "2026-12-30",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("already full", str(form.errors["room"]))

    def test_payment_month_is_normalized_and_paid_date_is_filled(self):
        room = Room.objects.create(number="T102", capacity=1, monthly_fee="8500.00")
        resident = Resident.objects.create(name="Resident", student_id="STU003", room=room)

        form = PaymentForm(data={
            "resident": resident.pk,
            "amount": "8500.00",
            "month": "2026-12-18",
            "status": "paid",
            "paid_on": "",
        })

        self.assertTrue(form.is_valid(), form.errors)
        payment = form.save()
        self.assertEqual(payment.month, date(2026, 12, 1))
        self.assertEqual(payment.paid_on, date(2026, 12, 1))

    def test_dashboard_renders_empty_hostel(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A good day starts")
        self.assertContains(response, "Room 101")

    def test_dashboard_requires_sign_in(self):
        self.client.logout()

        response = self.client.get("/")

        self.assertRedirects(response, "/accounts/login/?next=/")

    def test_default_layout_has_25_rooms_and_five_shared_spaces(self):
        expected_rooms = {str(number) for number in range(101, 126)}

        self.assertTrue(expected_rooms.issubset(set(Room.objects.values_list("number", flat=True))))
        self.assertEqual(sum(Room.objects.filter(number__in=expected_rooms).values_list("capacity", flat=True)), 100)
        self.assertFalse(Room.objects.filter(number__in=expected_rooms).exclude(room_type="quad").exists())
        self.assertEqual(HostelSpace.objects.count(), 5)

    def test_students_can_browse_rooms_without_admin_login(self):
        self.client.logout()

        response = self.client.get(reverse("choose_room"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "STEP 1 OF 4")
        self.assertContains(response, "STEP 1 · PICK YOUR ROOM")
        self.assertContains(response, "Room 101")
        self.assertContains(response, "4 beds available")
        self.assertContains(response, "100 beds")
        self.assertNotContains(response, "Fee Management")
        self.assertNotContains(response, "Hostel rules")

    def test_student_details_step_includes_fee_plan_choices(self):
        self.client.logout()
        room = Room.objects.get(number="101")

        response = self.client.get(reverse("request_room", args=[room.pk]))
        self.assertContains(response, "STEP 2 OF 4")
        self.assertContains(response, "FEE MANAGEMENT")
        self.assertContains(response, "1 month")
        self.assertContains(response, "5% OFF")
        self.assertContains(response, "10% OFF")
        self.assertContains(response, "15% OFF")
        self.assertEqual(
            [offer["total"] for offer in response.context["fee_offers"]],
            [
                Decimal("7500.00"),
                Decimal("21375.00"),
                Decimal("40500.00"),
                Decimal("76500.00"),
            ],
        )

        response = self.client.post(reverse("request_room", args=[room.pk]), {
            "name": "Plan student",
            "student_id": "PLAN001",
            "email": "plan@example.com",
            "phone": "9876543210",
            "course": "Computer Science",
            "plan_months": "3",
            "payment_percent": "50",
        })
        self.assertRedirects(response, reverse("pay_room_fee", args=[room.pk]))
        self.assertFalse(BookingRequest.objects.filter(student_id="PLAN001").exists())

    def test_upi_checkout_stays_disabled_until_admin_adds_qr(self):
        self.client.logout()
        room = Room.objects.get(number="101")
        self.client.post(reverse("request_room", args=[room.pk]), {
            "name": "QR student",
            "student_id": "QR001",
            "email": "qr@example.com",
            "phone": "9876543210",
            "course": "Computer Science",
            "plan_months": "3",
            "payment_percent": "100",
        })

        response = self.client.get(reverse("pay_room_fee", args=[room.pk]))

        self.assertContains(response, "UPI ID is not configured yet.")
        self.assertContains(response, "Debit card")
        self.assertNotContains(response, "Submit payment reference")
        self.assertNotContains(response, "Open UPI app")
        self.assertFalse(BookingRequest.objects.filter(student_id="QR001").exists())

    def test_new_rooms_default_to_four_beds(self):
        room = Room.objects.create(number="T105", monthly_fee="8500.00")

        self.assertEqual(room.capacity, 4)
        self.assertEqual(room.room_type, "quad")

    @override_settings(HOSTEL_UPI_ID="haven@upi")
    def test_upi_reference_creates_pending_payment_and_room_request(self):
        self.client.logout()
        room = Room.objects.get(number="101")

        self.client.post(reverse("request_room", args=[room.pk]), {
            "name": "New student",
            "student_id": "STU004",
            "email": "student@example.com",
            "phone": "9876543210",
            "course": "Computer Science",
            "plan_months": "3",
            "payment_percent": "50",
        })

        qr_page = self.client.get(reverse("pay_room_fee", args=[room.pk]))
        self.assertTrue(qr_page.context["qr_data_uri"].startswith("data:image/svg+xml;base64,"))
        self.assertTrue(qr_page.context["upi_payment_uri"].startswith("upi://pay?"))
        self.assertContains(qr_page, "Google Pay")
        self.assertContains(qr_page, "PhonePe")
        self.assertContains(qr_page, "Paytm")
        self.assertContains(qr_page, "Open UPI app")
        self.assertContains(qr_page, "Debit card")
        self.assertContains(qr_page, "₹10687.50")

        response = self.client.post(reverse("pay_room_fee", args=[room.pk]), {
            "transaction_reference": "utr123456789",
        })

        payment = BookingPayment.objects.get(transaction_reference="UTR123456789")
        self.assertRedirects(
            response,
            reverse("payment_status", kwargs={"token": payment.public_token}),
        )
        confirmation = self.client.get(response.url)
        self.assertContains(confirmation, "This is not a payment success confirmation")
        self.assertContains(confirmation, "₹10687.50")
        self.assertEqual(payment.status, BookingPayment.STATUS_SUBMITTED)
        self.assertEqual(payment.payment_percent, 50)
        self.assertEqual(payment.amount, Decimal("21375.00"))
        self.assertEqual(payment.amount_paid, Decimal("10687.50"))
        self.assertEqual(payment.outstanding_balance, Decimal("10687.50"))
        booking = payment.booking
        self.assertEqual(booking.status, BookingRequest.STATUS_PENDING)
        room.refresh_from_db()
        self.assertEqual(room.pending_beds, 1)
        self.assertEqual(room.available_beds, 3)
        self.assertFalse(Resident.objects.filter(student_id="STU004").exists())

    @override_settings(HOSTEL_UPI_ID="haven@upi")
    def test_full_payment_option_charges_the_entire_plan_amount(self):
        self.client.logout()
        room = Room.objects.get(number="101")
        self.client.post(reverse("request_room", args=[room.pk]), {
            "name": "Full payment student",
            "student_id": "FULL001",
            "email": "full@example.com",
            "phone": "9876543210",
            "course": "Computer Science",
            "plan_months": "1",
            "payment_percent": "100",
        })

        response = self.client.post(reverse("pay_room_fee", args=[room.pk]), {
            "transaction_reference": "FULLPAY123",
        })

        payment = BookingPayment.objects.get(transaction_reference="FULLPAY123")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(payment.amount, Decimal("7500.00"))
        self.assertEqual(payment.amount_paid, Decimal("7500.00"))
        self.assertEqual(payment.outstanding_balance, Decimal("0.00"))

    def test_calendar_month_addition_clamps_end_of_month(self):
        self.assertEqual(add_calendar_months(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(add_calendar_months(date(2024, 1, 31), 1), date(2024, 2, 29))

    def test_payment_amount_rounds_to_cents_and_upi_uri_contains_amount_and_recipient(self):
        self.assertEqual(amount_for_payment(Decimal("21.01"), 50), Decimal("10.51"))
        uri = build_upi_uri(
            "hostel@upi",
            "Haven Hostel",
            Decimal("10687.50"),
            "Room 101 stay",
        )

        query = parse_qs(urlparse(uri).query)
        self.assertEqual(urlparse(uri).scheme, "upi")
        self.assertEqual(query["pa"], ["hostel@upi"])
        self.assertEqual(query["pn"], ["Haven Hostel"])
        self.assertEqual(query["am"], ["10687.50"])
        self.assertEqual(query["cu"], ["INR"])

    @override_settings(HOSTEL_UPI_ID="haven@upi", HOSTEL_PAYEE_NAME="Haven Hostel")
    def test_upi_payment_uri_is_available_for_supported_payment_apps(self):
        uri = create_upi_payment_uri(Decimal("8500.00"), "Room 101 stay")

        query = parse_qs(urlparse(uri).query)
        self.assertEqual(urlparse(uri).scheme, "upi")
        self.assertEqual(query["pa"], ["haven@upi"])
        self.assertEqual(query["am"], ["8500.00"])

    def test_admin_verification_confirms_room_and_sends_receipt(self):
        room = Room.objects.create(number="T106", capacity=1, monthly_fee="8500.00")
        booking = BookingRequest.objects.create(
            name="New student",
            student_id="STU006",
            email="student@example.com",
            phone="9876543210",
            course="Computer Science",
            room=room,
        )
        payment = BookingPayment.objects.create(
            booking=booking,
            plan_months=3,
            discount_percent=5,
            regular_amount="25500.00",
            amount="24225.00",
            amount_paid="24225.00",
            transaction_reference="VERIFY123456",
        )
        admin_user = get_user_model().objects.get(username="hostel-admin")
        admin_user.is_staff = True
        admin_user.is_superuser = True
        admin_user.save(update_fields=["is_staff", "is_superuser"])
        self.client.logout()
        self.assertTrue(self.client.login(username="hostel-admin", password="test-password"))

        with patch("hostel.admin.send_student_payment_receipt", return_value=True) as send_receipt:
            response = self.client.post(reverse("admin:hostel_bookingpayment_changelist"), {
                "action": "verify_selected_payments",
                "_selected_action": [str(payment.pk)],
                "index": "0",
            })

        self.assertEqual(response.status_code, 302)
        payment.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual(payment.status, BookingPayment.STATUS_VERIFIED)
        self.assertEqual(booking.status, BookingRequest.STATUS_APPROVED)
        resident = Resident.objects.get(student_id="STU006", room=room)
        self.assertEqual(resident.plan_months, 3)
        self.assertEqual(resident.checkout_date, add_calendar_months(timezone.localdate(), 3))
        self.assertEqual(payment.checkout_date, resident.checkout_date)
        send_receipt.assert_called_once()

    @override_settings(HOSTEL_UPI_ID="haven@upi")
    def test_renewal_payment_extends_active_resident_after_admin_verification(self):
        room = Room.objects.create(number="T107", capacity=1, monthly_fee="8500.00")
        booking = BookingRequest.objects.create(
            name="Renewing student",
            student_id="STU007",
            email="renew@example.com",
            phone="9876543210",
            course="Computer Science",
            room=room,
            status=BookingRequest.STATUS_APPROVED,
        )
        resident = Resident.objects.create(
            name=booking.name,
            student_id=booking.student_id,
            email=booking.email,
            room=room,
            plan_months=1,
            checkout_date=timezone.localdate() + timedelta(days=5),
        )
        previous_payment = BookingPayment.objects.create(
            booking=booking,
            plan_months=1,
            discount_percent=0,
            regular_amount="8500.00",
            amount="8500.00",
            amount_paid="8500.00",
            transaction_reference="PREVIOUS123",
            status=BookingPayment.STATUS_VERIFIED,
        )
        previous_checkout_date = resident.checkout_date

        self.client.logout()
        response = self.client.post(
            reverse("renewal_payment", kwargs={"token": previous_payment.public_token}),
            {"plan_months": "3", "payment_percent": "50"},
        )
        self.assertRedirects(
            response,
            reverse("renewal_qr_payment", kwargs={"token": previous_payment.public_token}),
        )
        response = self.client.post(
            reverse("renewal_qr_payment", kwargs={"token": previous_payment.public_token}),
            {"transaction_reference": "RENEW123456"},
        )

        renewal = BookingPayment.objects.get(transaction_reference="RENEW123456")
        self.assertTrue(renewal.is_renewal)
        self.assertEqual(renewal.status, BookingPayment.STATUS_SUBMITTED)
        self.assertEqual(renewal.payment_percent, 50)
        self.assertEqual(renewal.amount_paid, Decimal("12112.50"))
        self.assertEqual(renewal.outstanding_balance, Decimal("12112.50"))
        resident.refresh_from_db()
        self.assertEqual(resident.departure_intent, "renew")
        self.assertEqual(resident.checkout_date, previous_checkout_date)

        admin_user = get_user_model().objects.get(username="hostel-admin")
        admin_user.is_staff = True
        admin_user.is_superuser = True
        admin_user.save(update_fields=["is_staff", "is_superuser"])
        self.assertTrue(self.client.login(username="hostel-admin", password="test-password"))
        with patch("hostel.admin.send_student_payment_receipt", return_value=True):
            response = self.client.post(reverse("admin:hostel_bookingpayment_changelist"), {
                "action": "verify_selected_payments",
                "_selected_action": [str(renewal.pk)],
                "index": "0",
            })

        self.assertEqual(response.status_code, 302)
        renewal.refresh_from_db()
        resident.refresh_from_db()
        self.assertEqual(renewal.status, BookingPayment.STATUS_VERIFIED)
        self.assertEqual(
            resident.checkout_date,
            add_calendar_months(previous_checkout_date, 3),
        )
        self.assertEqual(renewal.checkout_date, resident.checkout_date)
        self.assertEqual(booking.status, BookingRequest.STATUS_APPROVED)
        self.assertTrue(resident.is_active)

    @override_settings(
        HOSTEL_ADMIN_EMAIL="admin@example.com",
        EMAIL_HOST="smtp.example.com",
        DEFAULT_FROM_EMAIL="hostel@example.com",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_checkout_reminder_command_is_idempotent_and_does_not_check_out_resident(self):
        room = Room.objects.create(number="T108", capacity=1, monthly_fee="8500.00")
        resident = Resident.objects.create(
            name="Reminder student",
            student_id="REM001",
            email="reminder@example.com",
            room=room,
            plan_months=1,
            checkout_date=timezone.localdate() + timedelta(days=7),
        )

        call_command("send_checkout_reminders")
        call_command("send_checkout_reminders")

        resident.refresh_from_db()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("checkout date", mail.outbox[0].body.lower())
        self.assertIsNotNone(resident.checkout_reminder_sent_at)
        self.assertTrue(resident.is_active)

    def test_student_can_choose_checkout_during_final_week_without_auto_checkout(self):
        room = Room.objects.create(number="T109", capacity=1, monthly_fee="8500.00")
        booking = BookingRequest.objects.create(
            name="Leaving student",
            student_id="OUT001",
            email="leaving@example.com",
            phone="9876543210",
            course="Computer Science",
            room=room,
            status=BookingRequest.STATUS_APPROVED,
        )
        resident = Resident.objects.create(
            name=booking.name,
            student_id=booking.student_id,
            room=room,
            checkout_date=timezone.localdate() + timedelta(days=7),
        )
        payment = BookingPayment.objects.create(
            booking=booking,
            plan_months=1,
            discount_percent=0,
            regular_amount="8500.00",
            amount="8500.00",
            transaction_reference="CHECKOUT123",
            status=BookingPayment.STATUS_VERIFIED,
        )

        self.client.logout()
        response = self.client.get(reverse("payment_status", kwargs={"token": payment.public_token}))
        self.assertContains(response, "I plan to check out")
        self.assertContains(response, "Renew and choose a plan")

        response = self.client.post(
            reverse("set_departure_intent", kwargs={"token": payment.public_token}),
            {"departure_intent": "checkout"},
        )

        self.assertRedirects(response, reverse("payment_status", kwargs={"token": payment.public_token}))
        resident.refresh_from_db()
        self.assertEqual(resident.departure_intent, "checkout")
        self.assertTrue(resident.is_active)

    def test_payment_records_are_staff_only_and_split_pending_and_verified(self):
        room = Room.objects.create(number="T110", capacity=2, monthly_fee="8500.00")
        pending_booking = BookingRequest.objects.create(
            name="Pending student",
            student_id="PEND001",
            email="pending@example.com",
            phone="9876543210",
            course="Science",
            room=room,
        )
        verified_booking = BookingRequest.objects.create(
            name="Paid student",
            student_id="PAID001",
            email="paid@example.com",
            phone="9876543211",
            course="Science",
            room=room,
            status=BookingRequest.STATUS_APPROVED,
        )
        BookingPayment.objects.create(
            booking=pending_booking,
            plan_months=1,
            discount_percent=0,
            regular_amount="8500.00",
            amount="8500.00",
            amount_paid="4250.00",
            payment_percent=50,
            transaction_reference="PENDING123",
        )
        BookingPayment.objects.create(
            booking=verified_booking,
            plan_months=1,
            discount_percent=0,
            regular_amount="8500.00",
            amount="8500.00",
            amount_paid="4250.00",
            payment_percent=50,
            transaction_reference="PAID12345",
            status=BookingPayment.STATUS_VERIFIED,
        )

        response = self.client.get(reverse("payments"))
        self.assertRedirects(response, "/admin/login/?next=/payments/")

        admin_user = get_user_model().objects.get(username="hostel-admin")
        admin_user.is_staff = True
        admin_user.save(update_fields=["is_staff"])
        self.assertTrue(self.client.login(username="hostel-admin", password="test-password"))
        response = self.client.get(reverse("payments"))

        self.assertContains(response, "Awaiting verification")
        self.assertContains(response, "Verified payments")
        self.assertContains(response, "Pending student")
        self.assertContains(response, "Paid student")
        self.assertContains(response, "Balances due at hostel")
        self.assertContains(response, "₹4250.00")

    def test_admin_can_record_remaining_balance_paid(self):
        room = Room.objects.create(number="T111", capacity=1, monthly_fee="8500.00")
        booking = BookingRequest.objects.create(
            name="Balance student",
            student_id="BAL001",
            email="balance@example.com",
            phone="9876543210",
            course="Science",
            room=room,
            status=BookingRequest.STATUS_APPROVED,
        )
        payment = BookingPayment.objects.create(
            booking=booking,
            plan_months=1,
            discount_percent=0,
            regular_amount="8500.00",
            amount="8500.00",
            amount_paid="4250.00",
            payment_percent=50,
            transaction_reference="BALANCE123",
            status=BookingPayment.STATUS_VERIFIED,
        )
        admin_user = get_user_model().objects.get(username="hostel-admin")
        admin_user.is_staff = True
        admin_user.save(update_fields=["is_staff"])
        self.assertTrue(self.client.login(username="hostel-admin", password="test-password"))

        response = self.client.post(reverse("mark_balance_paid", args=[payment.pk]))

        self.assertRedirects(response, reverse("payments"))
        payment.refresh_from_db()
        self.assertEqual(payment.balance_paid, Decimal("4250.00"))
        self.assertEqual(payment.outstanding_balance, Decimal("0.00"))
        self.assertEqual(payment.balance_paid_by, admin_user)
        self.assertEqual(payment.balance_paid_on, timezone.localdate())

    def test_approving_room_request_creates_resident_and_confirms_bed(self):
        room = Room.objects.create(number="T104", capacity=1, monthly_fee="8500.00")
        booking = BookingRequest.objects.create(
            name="New student",
            student_id="STU005",
            email="student@example.com",
            phone="9876543210",
            course="Computer Science",
            room=room,
        )
        admin_user = get_user_model().objects.get(username="hostel-admin")
        admin_user.is_staff = True
        admin_user.save(update_fields=["is_staff"])

        response = self.client.post(reverse("approve_booking", args=[booking.pk]))

        self.assertRedirects(response, reverse("booking_requests"))
        booking.refresh_from_db()
        self.assertEqual(booking.status, BookingRequest.STATUS_APPROVED)
        self.assertTrue(Resident.objects.filter(student_id="STU005", room=room).exists())
        room.refresh_from_db()
        self.assertEqual(room.available_beds, 0)
