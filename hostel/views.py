import logging
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import F, Prefetch, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .forms import BookingRequestForm, FeePlanForm, PaymentForm, ResidentForm, RoomForm, UPIReferenceForm
from .dates import add_calendar_months
from .models import BookingPayment, BookingRequest, HostelSpace, Payment, Resident, Room
from .notifications import send_admin_payment_alert
from .payment_utils import amount_for_payment, create_upi_payment_uri, create_upi_qr_data_uri


logger = logging.getLogger(__name__)

BOOKING_DETAILS_SESSION_KEY = "hostel_booking_details"
BOOKING_ROOM_SESSION_KEY = "hostel_booking_room_id"
BOOKING_PLAN_SESSION_KEY = "hostel_booking_plan_months"
BOOKING_PAYMENT_PERCENT_SESSION_KEY = "hostel_booking_payment_percent"
RENEWAL_TOKEN_SESSION_KEY = "hostel_renewal_token"
RENEWAL_PLAN_SESSION_KEY = "hostel_renewal_plan_months"
RENEWAL_PAYMENT_PERCENT_SESSION_KEY = "hostel_renewal_payment_percent"


@login_required
def dashboard(request):
    active_residents = Resident.objects.filter(is_active=True)
    rooms = Room.objects.all()
    current_month = timezone.localdate().replace(day=1)
    month_payments = Payment.objects.filter(month__year=current_month.year, month__month=current_month.month)
    collected = month_payments.filter(status="paid").aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    outstanding = month_payments.filter(status="pending").aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    month_total = collected + outstanding
    total_beds = sum(room.capacity for room in rooms)
    occupied_beds = sum(room.occupied_beds for room in rooms)

    context = {
        "active_page": "dashboard",
        "resident_count": active_residents.count(),
        "room_count": rooms.count(),
        "total_beds": total_beds,
        "occupied_beds": occupied_beds,
        "occupancy_percent": round(occupied_beds * 100 / total_beds) if total_beds else 0,
        "collected": collected,
        "outstanding": outstanding,
        "collection_percent": round(collected * 100 / month_total) if month_total else 0,
        "rooms": rooms[:5],
        "recent_residents": active_residents.select_related("room")[:5],
        "recent_payments": month_payments.select_related("resident").order_by("-paid_on", "-id")[:4],
        "pending_requests": BookingRequest.objects.filter(status=BookingRequest.STATUS_PENDING).count(),
        "current_month": current_month,
    }
    return render(request, "hostel/dashboard.html", context)


@login_required
def residents(request):
    query = request.GET.get("q", "").strip()
    resident_list = Resident.objects.select_related("room").all()
    if query:
        resident_list = resident_list.filter(
            Q(name__icontains=query) | Q(student_id__icontains=query) | Q(course__icontains=query)
        )
    return render(request, "hostel/residents.html", {
        "active_page": "residents",
        "residents": resident_list,
        "query": query,
    })


@login_required
def add_resident(request):
    form = ResidentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Resident added successfully.")
        return redirect("residents")
    return render(request, "hostel/form.html", {
        "active_page": "residents",
        "form": form,
        "title": "Add a resident",
        "eyebrow": "RESIDENT DIRECTORY",
        "back_url": "residents",
        "submit_label": "Save resident",
    })


@login_required
def rooms(request):
    room_list = Room.objects.all()
    return render(request, "hostel/rooms.html", {
        "active_page": "rooms",
        "rooms": room_list,
        "spaces": HostelSpace.objects.all(),
        "total_beds": sum(room.capacity for room in room_list),
        "occupied_beds": sum(room.occupied_beds for room in room_list),
        "pending_beds": sum(room.pending_beds for room in room_list),
    })


def fee_offers_for(monthly_fee):
    fee_offers = []
    if monthly_fee:
        for months, discount in [(1, 0), (3, 5), (6, 10), (12, 15)]:
            regular_total = monthly_fee * months
            savings = (regular_total * Decimal(discount) / Decimal(100)).quantize(
                Decimal("0.01"),
                rounding=ROUND_HALF_UP,
            )
            discounted_total = regular_total - savings
            fee_offers.append({
                "months": months,
                "discount": discount,
                "regular_total": regular_total,
                "savings": savings,
                "total": discounted_total,
                "half_amount": (discounted_total / Decimal(2)).quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                ),
                "per_month": (discounted_total / months).quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                ),
            })
    return fee_offers


def choose_room(request):
    room_list = Room.objects.all()
    return render(request, "hostel/choose_room.html", {
        "rooms": room_list,
        "spaces": HostelSpace.objects.all(),
        "total_beds": sum(room.capacity for room in room_list),
        "available_room_count": sum(1 for room in room_list if room.available_beds),
    })


def request_room(request, room_id):
    room = get_object_or_404(Room, pk=room_id)
    if room.available_beds <= 0:
        messages.error(request, "This room has no beds available right now. Please choose another room.")
        return redirect("choose_room")

    initial_details = (
        request.session.get(BOOKING_DETAILS_SESSION_KEY)
        if _has_booking_session(request, room.pk)
        else None
    )
    form = BookingRequestForm(
        request.POST if request.method == "POST" else None,
        initial=initial_details,
    )
    fee_offers = fee_offers_for(room.monthly_fee)
    initial_plan = request.session.get(BOOKING_PLAN_SESSION_KEY) if initial_details else None
    plan_form = FeePlanForm(
        request.POST if request.method == "POST" else None,
        initial={
            "plan_months": initial_plan,
            "payment_percent": request.session.get(BOOKING_PAYMENT_PERCENT_SESSION_KEY, 100),
        } if initial_plan else None,
    )
    if request.method == "POST":
        details_valid = form.is_valid()
        plan_valid = plan_form.is_valid() if fee_offers else False
        if details_valid and plan_valid:
            request.session[BOOKING_DETAILS_SESSION_KEY] = form.cleaned_data
            request.session[BOOKING_ROOM_SESSION_KEY] = room.pk
            request.session[BOOKING_PLAN_SESSION_KEY] = plan_form.cleaned_data["plan_months"]
            request.session[BOOKING_PAYMENT_PERCENT_SESSION_KEY] = plan_form.cleaned_data["payment_percent"]
            request.session.set_expiry(30 * 60)
            return redirect("pay_room_fee", room_id=room.pk)

    return render(request, "hostel/room_request.html", {
        "room": room,
        "form": form,
        "plan_form": plan_form,
        "fee_offers": fee_offers,
        "selected_plan": request.POST.get("plan_months", str(initial_plan or "")),
        "selected_payment_percent": request.POST.get(
            "payment_percent",
            str(request.session.get(BOOKING_PAYMENT_PERCENT_SESSION_KEY, 100)),
        ),
    })


def _has_booking_session(request, room_id):
    return (
        request.session.get(BOOKING_ROOM_SESSION_KEY) == room_id
        and bool(request.session.get(BOOKING_DETAILS_SESSION_KEY))
    )


def _clear_booking_session(request):
    for key in (
        BOOKING_DETAILS_SESSION_KEY,
        BOOKING_ROOM_SESSION_KEY,
        BOOKING_PLAN_SESSION_KEY,
        BOOKING_PAYMENT_PERCENT_SESSION_KEY,
    ):
        request.session.pop(key, None)
    request.session.set_expiry(None)


def pay_room_fee(request, room_id):
    room = get_object_or_404(Room, pk=room_id)
    if not _has_booking_session(request, room.pk):
        messages.info(request, "Enter your student details first to continue.")
        return redirect("request_room", room_id=room.pk)
    if room.available_beds <= 0:
        _clear_booking_session(request)
        messages.error(request, "This room no longer has a bed available. Please choose another room.")
        return redirect("choose_room")

    selected_months = request.session.get(BOOKING_PLAN_SESSION_KEY)
    selected_offer = next(
        (offer for offer in fee_offers_for(room.monthly_fee) if offer["months"] == selected_months),
        None,
    )
    if not selected_offer:
        messages.info(request, "Choose a stay plan before making payment.")
        return redirect("request_room", room_id=room.pk)

    selected_percent = request.session.get(BOOKING_PAYMENT_PERCENT_SESSION_KEY, 100)
    if selected_percent not in {50, 100}:
        messages.info(request, "Choose a payment option before continuing.")
        return redirect("request_room", room_id=room.pk)
    amount_due = amount_for_payment(selected_offer["total"], selected_percent)
    balance_due = selected_offer["total"] - amount_due
    payment_note = f"Haven Hostel Room {room.number} {selected_offer['months']} month stay"
    upi_payment_uri = create_upi_payment_uri(amount_due, payment_note)
    qr_data_uri = create_upi_qr_data_uri(amount_due, payment_note)

    reference_form = UPIReferenceForm(request.POST or None)
    if request.method == "POST":
        if not qr_data_uri:
            messages.error(request, "UPI payment is not available until the hostel UPI ID is configured.")
        elif reference_form.is_valid():
            booking_form = BookingRequestForm(data=request.session[BOOKING_DETAILS_SESSION_KEY])
            if not booking_form.is_valid():
                _clear_booking_session(request)
                messages.error(request, "Your student details need to be entered again before payment.")
                return redirect("request_room", room_id=room.pk)

            booking = None
            payment = None
            submission_error = ""
            reference = reference_form.cleaned_data["transaction_reference"]
            try:
                with transaction.atomic():
                    locked_room = Room.objects.select_for_update().get(pk=room.pk)
                    student_id = booking_form.cleaned_data["student_id"]
                    if locked_room.available_beds <= 0:
                        submission_error = "This room was just reserved. Please choose another available room."
                    elif (
                        Resident.objects.filter(student_id__iexact=student_id).exists()
                        or BookingRequest.objects.filter(
                            student_id__iexact=student_id,
                            status=BookingRequest.STATUS_PENDING,
                        ).exists()
                    ):
                        submission_error = "This student ID already has a resident or room request."
                    else:
                        booking = booking_form.save(commit=False)
                        booking.room = locked_room
                        booking.save()
                        payment = BookingPayment.objects.create(
                            booking=booking,
                            plan_months=selected_offer["months"],
                            discount_percent=selected_offer["discount"],
                            regular_amount=selected_offer["regular_total"],
                            amount=selected_offer["total"],
                            payment_percent=selected_percent,
                            amount_paid=amount_due,
                            transaction_reference=reference,
                        )
            except IntegrityError:
                if BookingPayment.objects.filter(transaction_reference=reference).exists():
                    reference_form.add_error(
                        "transaction_reference",
                        "This transaction reference has already been submitted.",
                    )
                else:
                    raise

            if submission_error:
                _clear_booking_session(request)
                messages.error(request, submission_error)
                return redirect("choose_room")
            if payment:
                _clear_booking_session(request)
                messages.success(
                    request,
                    "UPI reference submitted. Payment is awaiting admin verification; the room is not confirmed yet.",
                )
                if not send_admin_payment_alert(payment):
                    messages.warning(
                        request,
                        "The payment is saved for the admin. Email alerts will work after SMTP and the admin email are configured.",
                    )
                return redirect("payment_status", token=payment.public_token)

    return render(request, "hostel/upi_payment.html", {
        "room": room,
        "offer": selected_offer,
        "amount_due": amount_due,
        "balance_due": balance_due,
        "payment_percent": selected_percent,
        "reference_form": reference_form,
        "upi_payment_uri": upi_payment_uri,
        "qr_data_uri": qr_data_uri,
    })


def payment_status(request, token):
    payment = get_object_or_404(
        BookingPayment.objects.select_related("booking", "booking__room"),
        public_token=token,
    )
    resident = Resident.objects.select_related("room").filter(
        student_id__iexact=payment.booking.student_id,
    ).first()
    today = timezone.localdate()
    days_until_checkout = (
        (resident.checkout_date - today).days
        if resident and resident.checkout_date
        else None
    )
    pending_renewal = BookingPayment.objects.filter(
        booking=payment.booking,
        is_renewal=True,
        status=BookingPayment.STATUS_SUBMITTED,
    ).order_by("-submitted_at").first()
    visit_by = None
    if payment.status == BookingPayment.STATUS_VERIFIED and not payment.is_renewal:
        verified_at = payment.verified_at or timezone.now()
        visit_by = timezone.localtime(verified_at).date() + timedelta(days=7)
    return render(request, "hostel/payment_status.html", {
        "payment": payment,
        "resident": resident,
        "days_until_checkout": days_until_checkout,
        "can_manage_departure": bool(
            payment.status == BookingPayment.STATUS_VERIFIED
            and resident
            and resident.is_active
            and days_until_checkout is not None
            and days_until_checkout <= 7
            and not pending_renewal
        ),
        "pending_renewal": pending_renewal,
        "visit_by": visit_by,
        "email_configured": bool(settings.EMAIL_HOST and settings.DEFAULT_FROM_EMAIL),
    })


@require_POST
def set_departure_intent(request, token):
    payment = get_object_or_404(
        BookingPayment.objects.select_related("booking"),
        public_token=token,
        status=BookingPayment.STATUS_VERIFIED,
    )
    resident = get_object_or_404(
        Resident,
        student_id__iexact=payment.booking.student_id,
        is_active=True,
    )
    today = timezone.localdate()
    if not resident.checkout_date or resident.checkout_date > today + timedelta(days=7):
        messages.error(request, "Checkout or renewal choices are available during the seven days before checkout.")
        return redirect("payment_status", token=token)

    choice = request.POST.get("departure_intent")
    if choice == "renew":
        return redirect("renewal_payment", token=token)
    if choice != "checkout":
        messages.error(request, "Choose whether you plan to check out or renew.")
        return redirect("payment_status", token=token)

    if BookingPayment.objects.filter(
        booking=payment.booking,
        is_renewal=True,
        status=BookingPayment.STATUS_SUBMITTED,
    ).exists():
        messages.info(request, "A renewal payment is already awaiting admin verification.")
        return redirect("payment_status", token=token)

    resident.departure_intent = "checkout"
    resident.departure_intent_at = timezone.now()
    resident.save(update_fields=["departure_intent", "departure_intent_at"])
    messages.success(request, "Your checkout choice was sent to the hostel admin. Your stay remains active until the admin checks you out.")
    return redirect("payment_status", token=token)


def renewal_payment(request, token):
    previous_payment = get_object_or_404(
        BookingPayment.objects.select_related("booking", "booking__room"),
        public_token=token,
        status=BookingPayment.STATUS_VERIFIED,
    )
    booking = previous_payment.booking
    resident = get_object_or_404(
        Resident.objects.select_related("room"),
        student_id__iexact=booking.student_id,
        is_active=True,
    )
    if booking.status != BookingRequest.STATUS_APPROVED:
        messages.error(request, "This stay is not approved for renewal. Please contact the hostel office.")
        return redirect("payment_status", token=token)

    pending_renewal = BookingPayment.objects.filter(
        booking=booking,
        is_renewal=True,
        status=BookingPayment.STATUS_SUBMITTED,
    ).order_by("-submitted_at").first()
    if pending_renewal:
        return redirect("payment_status", token=pending_renewal.public_token)

    room = resident.room or booking.room
    fee_offers = fee_offers_for(room.monthly_fee)
    today = timezone.localdate()
    if resident.checkout_date and resident.checkout_date > today + timedelta(days=7):
        messages.error(request, "Renewal payment is available during the final seven days before checkout.")
        return redirect("payment_status", token=token)

    plan_form = FeePlanForm(request.POST or None, initial={"payment_percent": 100})
    if request.method == "POST" and plan_form.is_valid():
        selected_months = plan_form.cleaned_data["plan_months"]
        selected_offer = next(
            (offer for offer in fee_offers if offer["months"] == selected_months),
            None,
        )
        if not selected_offer:
            plan_form.add_error("plan_months", "Choose one of the available stay plans.")
        else:
            request.session[RENEWAL_TOKEN_SESSION_KEY] = str(token)
            request.session[RENEWAL_PLAN_SESSION_KEY] = selected_months
            request.session[RENEWAL_PAYMENT_PERCENT_SESSION_KEY] = plan_form.cleaned_data["payment_percent"]
            request.session.set_expiry(30 * 60)
            return redirect("renewal_qr_payment", token=token)

    return render(request, "hostel/renewal_payment.html", {
        "previous_payment": previous_payment,
        "resident": resident,
        "room": room,
        "fee_offers": fee_offers,
        "plan_form": plan_form,
        "selected_plan": request.POST.get("plan_months", ""),
        "selected_payment_percent": request.POST.get("payment_percent", "100"),
    })


def renewal_qr_payment(request, token):
    previous_payment = get_object_or_404(
        BookingPayment.objects.select_related("booking", "booking__room"),
        public_token=token,
        status=BookingPayment.STATUS_VERIFIED,
    )
    booking = previous_payment.booking
    resident = get_object_or_404(
        Resident.objects.select_related("room"),
        student_id__iexact=booking.student_id,
        is_active=True,
    )
    if request.session.get(RENEWAL_TOKEN_SESSION_KEY) != str(token):
        messages.info(request, "Choose a renewal plan before making payment.")
        return redirect("renewal_payment", token=token)
    try:
        selected_months = int(request.session[RENEWAL_PLAN_SESSION_KEY])
        selected_percent = int(request.session[RENEWAL_PAYMENT_PERCENT_SESSION_KEY])
    except (KeyError, TypeError, ValueError):
        messages.info(request, "Choose a renewal plan before making payment.")
        return redirect("renewal_payment", token=token)

    room = resident.room or booking.room
    selected_offer = next(
        (offer for offer in fee_offers_for(room.monthly_fee) if offer["months"] == selected_months),
        None,
    )
    if not selected_offer or selected_percent not in {50, 100}:
        messages.error(request, "The selected renewal plan is no longer available. Please choose it again.")
        return redirect("renewal_payment", token=token)

    amount_due = amount_for_payment(selected_offer["total"], selected_percent)
    balance_due = selected_offer["total"] - amount_due
    payment_note = f"Haven Hostel Room {room.number} {selected_months} month renewal"
    upi_payment_uri = create_upi_payment_uri(amount_due, payment_note)
    qr_data_uri = create_upi_qr_data_uri(amount_due, payment_note)
    reference_form = UPIReferenceForm(request.POST or None)
    if request.method == "POST":
        if not qr_data_uri:
            messages.error(request, "UPI payment is not available until the hostel UPI ID is configured.")
        elif reference_form.is_valid():
            payment = None
            reference = reference_form.cleaned_data["transaction_reference"]
            try:
                with transaction.atomic():
                    locked_booking = BookingRequest.objects.select_for_update().get(pk=booking.pk)
                    locked_resident = Resident.objects.select_for_update().get(pk=resident.pk)
                    pending_renewal = BookingPayment.objects.filter(
                        booking=locked_booking,
                        is_renewal=True,
                        status=BookingPayment.STATUS_SUBMITTED,
                    ).order_by("-submitted_at").first()
                    if pending_renewal:
                        messages.info(request, "A renewal payment is already awaiting admin verification.")
                        return redirect("payment_status", token=pending_renewal.public_token)
                    if locked_booking.status != BookingRequest.STATUS_APPROVED or not locked_resident.is_active:
                        messages.error(request, "This stay is no longer active and cannot be renewed online.")
                        return redirect("payment_status", token=token)

                    payment = BookingPayment.objects.create(
                        booking=locked_booking,
                        plan_months=selected_offer["months"],
                        discount_percent=selected_offer["discount"],
                        regular_amount=selected_offer["regular_total"],
                        amount=selected_offer["total"],
                        payment_percent=selected_percent,
                        amount_paid=amount_due,
                        transaction_reference=reference,
                        is_renewal=True,
                    )
                    locked_resident.departure_intent = "renew"
                    locked_resident.departure_intent_at = timezone.now()
                    locked_resident.save(update_fields=["departure_intent", "departure_intent_at"])
            except IntegrityError:
                if BookingPayment.objects.filter(transaction_reference=reference).exists():
                    reference_form.add_error(
                        "transaction_reference",
                        "This transaction reference has already been submitted.",
                    )
                else:
                    raise

            if payment:
                for key in (
                    RENEWAL_TOKEN_SESSION_KEY,
                    RENEWAL_PLAN_SESSION_KEY,
                    RENEWAL_PAYMENT_PERCENT_SESSION_KEY,
                ):
                    request.session.pop(key, None)
                messages.success(
                    request,
                    "Renewal payment submitted. Your current checkout date stays in place until admin verification.",
                )
                if not send_admin_payment_alert(payment):
                    messages.warning(
                        request,
                        "Your renewal is saved for the admin. Email alerts will work after SMTP and the admin email are configured.",
                    )
                return redirect("payment_status", token=payment.public_token)

    return render(request, "hostel/renewal_qr_payment.html", {
        "previous_payment": previous_payment,
        "resident": resident,
        "room": room,
        "offer": selected_offer,
        "amount_due": amount_due,
        "balance_due": balance_due,
        "payment_percent": selected_percent,
        "reference_form": reference_form,
        "upi_payment_uri": upi_payment_uri,
        "qr_data_uri": qr_data_uri,
    })


@staff_member_required
def booking_requests(request):
    request_list = BookingRequest.objects.select_related("room").prefetch_related(
        Prefetch("fee_payments", queryset=BookingPayment.objects.order_by("-submitted_at")),
    )
    return render(request, "hostel/booking_requests.html", {
        "active_page": "requests",
        "requests": request_list,
        "pending_count": request_list.filter(status=BookingRequest.STATUS_PENDING).count(),
    })


@staff_member_required
@require_POST
def approve_booking(request, request_id):
    with transaction.atomic():
        booking = get_object_or_404(
            BookingRequest.objects.select_for_update(),
            pk=request_id,
        )
        if booking.status != BookingRequest.STATUS_PENDING:
            messages.info(request, "This room request has already been reviewed.")
            return redirect("booking_requests")
        fee_payment = booking.fee_payments.order_by("-submitted_at").first()
        if fee_payment and fee_payment.status != BookingPayment.STATUS_VERIFIED:
            messages.error(request, "Verify the student's payment before approving this room request.")
            return redirect("booking_requests")

        room = Room.objects.select_for_update().get(pk=booking.room_id)
        if Resident.objects.filter(student_id__iexact=booking.student_id).exists():
            messages.error(request, "This student ID is already registered. Resolve the duplicate before approving.")
            return redirect("booking_requests")

        other_pending = room.booking_requests.filter(status=BookingRequest.STATUS_PENDING).exclude(
            pk=booking.pk
        ).count()
        if room.capacity - room.occupied_beds - other_pending <= 0:
            messages.error(request, f"Room {room.number} no longer has a free bed for this request.")
            return redirect("booking_requests")

        Resident.objects.create(
            name=booking.name,
            student_id=booking.student_id,
            email=booking.email,
            phone=booking.phone,
            course=booking.course,
            room=room,
        )
        booking.status = BookingRequest.STATUS_APPROVED
        booking.save(update_fields=["status"])

    messages.success(request, f"{booking.name} is now assigned to Room {booking.room.number}.")
    return redirect("booking_requests")


@staff_member_required
@require_POST
def decline_booking(request, request_id):
    with transaction.atomic():
        booking = get_object_or_404(
            BookingRequest.objects.select_for_update(),
            pk=request_id,
            status=BookingRequest.STATUS_PENDING,
        )
        fee_payments = BookingPayment.objects.select_for_update().filter(
            booking=booking,
            status=BookingPayment.STATUS_SUBMITTED,
        )
        for fee_payment in fee_payments:
            fee_payment.status = BookingPayment.STATUS_REJECTED
            fee_payment.save(update_fields=["status"])
        booking.status = BookingRequest.STATUS_REJECTED
        booking.save(update_fields=["status"])
    messages.success(request, f"The request from {booking.name} was declined.")
    return redirect("booking_requests")


@login_required
def add_room(request):
    form = RoomForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Room added successfully.")
        return redirect("rooms")
    return render(request, "hostel/form.html", {
        "active_page": "rooms",
        "form": form,
        "title": "Add a room",
        "eyebrow": "ROOM MANAGEMENT",
        "back_url": "rooms",
        "submit_label": "Save room",
    })


@staff_member_required
def payments(request):
    payment_list = Payment.objects.select_related("resident").all()
    paid_total = payment_list.filter(status="paid").aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    pending_total = payment_list.filter(status="pending").aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    booking_payments = BookingPayment.objects.select_related(
        "booking",
        "booking__room",
        "balance_paid_by",
    )
    pending_booking_payments = booking_payments.filter(status=BookingPayment.STATUS_SUBMITTED)
    verified_booking_payments = booking_payments.filter(status=BookingPayment.STATUS_VERIFIED)
    balance_due_payments = verified_booking_payments.filter(
        amount__gt=F("amount_paid") + F("balance_paid"),
    )
    return render(request, "hostel/payments.html", {
        "active_page": "payments",
        "payments": payment_list,
        "paid_total": paid_total,
        "pending_total": pending_total,
        "booking_payments": booking_payments,
        "pending_booking_payments": pending_booking_payments,
        "verified_booking_payments": verified_booking_payments,
        "balance_due_payments": balance_due_payments,
    })


@staff_member_required
@require_POST
def mark_balance_paid(request, payment_id):
    with transaction.atomic():
        payment = get_object_or_404(
            BookingPayment.objects.select_for_update(),
            pk=payment_id,
        )
        if payment.status != BookingPayment.STATUS_VERIFIED:
            messages.error(request, "Verify the submitted payment before recording its remaining balance.")
            return redirect("payments")
        balance_due = payment.outstanding_balance
        if balance_due <= 0:
            messages.info(request, "This payment plan has no remaining balance.")
            return redirect("payments")
        payment.balance_paid += balance_due
        payment.balance_paid_on = timezone.localdate()
        payment.balance_paid_by = request.user
        payment.save(update_fields=["balance_paid", "balance_paid_on", "balance_paid_by"])
    messages.success(
        request,
        f"Recorded ₹{balance_due:.2f} as received from {payment.booking.name}.",
    )
    return redirect("payments")


@staff_member_required
def add_payment(request):
    form = PaymentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Payment record added successfully.")
        return redirect("payments")
    return render(request, "hostel/form.html", {
        "active_page": "payments",
        "form": form,
        "title": "Record a payment",
        "eyebrow": "FEE MANAGEMENT",
        "back_url": "payments",
        "submit_label": "Save payment",
    })
