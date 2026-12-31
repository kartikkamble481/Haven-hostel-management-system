import uuid

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


STAY_PLAN_CHOICES = [
    (1, "1 month"),
    (3, "3 months"),
    (6, "6 months"),
    (12, "12 months"),
]
DEPARTURE_INTENT_CHOICES = [
    ("checkout", "Will check out"),
    ("renew", "Requests renewal"),
]


class Room(models.Model):
    ROOM_TYPES = [
        ("single", "Single"),
        ("double", "Double sharing"),
        ("triple", "Triple sharing"),
        ("quad", "Four sharing"),
    ]

    number = models.CharField(max_length=12, unique=True)
    room_type = models.CharField(max_length=10, choices=ROOM_TYPES, default="quad")
    capacity = models.PositiveSmallIntegerField(default=4, validators=[MinValueValidator(1)])
    monthly_fee = models.DecimalField(
        "Monthly fee per student",
        max_digits=9,
        decimal_places=2,
        validators=[MinValueValidator(0)],
        help_text="Fee for one student sharing a bed; set the actual local rate.",
    )

    class Meta:
        ordering = ["number"]

    def __str__(self):
        return f"Room {self.number}"

    @property
    def occupied_beds(self):
        return self.residents.filter(is_active=True).count()

    @property
    def available_beds(self):
        return max(self.capacity - self.occupied_beds - self.pending_beds, 0)

    @property
    def pending_beds(self):
        return self.booking_requests.filter(status=BookingRequest.STATUS_PENDING).count()

    @property
    def is_full(self):
        return self.available_beds == 0


class HostelSpace(models.Model):
    name = models.CharField(max_length=50, unique=True)
    icon = models.CharField(max_length=8)
    description = models.CharField(max_length=120)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class Resident(models.Model):
    name = models.CharField(max_length=120)
    student_id = models.CharField(max_length=24, unique=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=20, blank=True)
    course = models.CharField(max_length=80, blank=True)
    room = models.ForeignKey(Room, on_delete=models.SET_NULL, null=True, blank=True, related_name="residents")
    check_in = models.DateField(default=timezone.localdate)
    plan_months = models.PositiveSmallIntegerField(choices=STAY_PLAN_CHOICES, null=True, blank=True)
    checkout_date = models.DateField(null=True, blank=True)
    checkout_reminder_sent_at = models.DateTimeField(null=True, blank=True)
    departure_intent = models.CharField(max_length=10, choices=DEPARTURE_INTENT_CHOICES, blank=True)
    departure_intent_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.student_id})"


class BookingRequest(models.Model):
    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending review"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Declined"),
    ]

    name = models.CharField(max_length=120)
    student_id = models.CharField(max_length=24)
    email = models.EmailField()
    phone = models.CharField(max_length=20)
    course = models.CharField(max_length=80)
    room = models.ForeignKey(Room, on_delete=models.PROTECT, related_name="booking_requests")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} — Room {self.room.number}"


class BookingPayment(models.Model):
    PLAN_CHOICES = STAY_PLAN_CHOICES
    PAYMENT_PERCENT_CHOICES = [
        (50, "50% now, balance at check-in"),
        (100, "100% now"),
    ]
    PAYMENT_METHOD_CHOICES = [
        ("online", "Online UPI"),
        ("cashfree", "Cashfree UPI checkout"),
        ("cash", "Cash at hostel"),
    ]
    STATUS_SUBMITTED = "submitted"
    STATUS_VERIFIED = "verified"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_SUBMITTED, "Awaiting payment verification"),
        (STATUS_VERIFIED, "Verified"),
        (STATUS_REJECTED, "Rejected"),
    ]

    booking = models.ForeignKey(
        BookingRequest,
        on_delete=models.CASCADE,
        related_name="fee_payments",
    )
    public_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    plan_months = models.PositiveSmallIntegerField(choices=PLAN_CHOICES)
    discount_percent = models.PositiveSmallIntegerField()
    regular_amount = models.DecimalField(max_digits=9, decimal_places=2)
    amount = models.DecimalField(max_digits=9, decimal_places=2)
    payment_percent = models.PositiveSmallIntegerField(choices=PAYMENT_PERCENT_CHOICES, default=100)
    amount_paid = models.DecimalField(max_digits=9, decimal_places=2, default=0)
    payment_method = models.CharField(
        max_length=10,
        choices=PAYMENT_METHOD_CHOICES,
        default="online",
    )
    gateway_order_id = models.CharField(max_length=100, unique=True, blank=True, null=True)
    gateway_payment_id = models.CharField(max_length=100, unique=True, blank=True, null=True)
    gateway_session_id = models.CharField(max_length=512, blank=True, default="")
    balance_paid = models.DecimalField(max_digits=9, decimal_places=2, default=0)
    balance_paid_on = models.DateField(null=True, blank=True)
    balance_paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_hostel_balances",
    )
    transaction_reference = models.CharField(max_length=100, unique=True, blank=True, null=True)
    is_renewal = models.BooleanField(default=False)
    checkout_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_SUBMITTED)
    submitted_at = models.DateTimeField(auto_now_add=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_hostel_payments",
    )

    class Meta:
        ordering = ["-submitted_at"]

    def __str__(self):
        return f"{self.booking.name} — Room {self.booking.room.number} — ₹{self.amount}"

    @property
    def outstanding_balance(self):
        return max(self.amount - self.amount_paid - self.balance_paid, 0)


class Payment(models.Model):
    PAYMENT_STATUSES = [
        ("paid", "Paid"),
        ("pending", "Pending"),
    ]

    resident = models.ForeignKey(Resident, on_delete=models.CASCADE, related_name="payments")
    amount = models.DecimalField(max_digits=9, decimal_places=2, validators=[MinValueValidator(0)])
    month = models.DateField(help_text="Choose any date in the billing month.")
    paid_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=PAYMENT_STATUSES, default="paid")

    class Meta:
        ordering = ["-month", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["resident", "month"], name="unique_resident_payment_month"),
        ]

    def __str__(self):
        return f"{self.resident.name} — {self.month:%B %Y}"

    @property
    def month_label(self):
        return self.month.strftime("%B %Y")
