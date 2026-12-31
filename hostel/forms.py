from django import forms

from .models import BookingPayment, BookingRequest, Payment, Resident, Room


class StyledModelForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"


class ResidentForm(StyledModelForm):
    class Meta:
        model = Resident
        fields = ["name", "student_id", "email", "phone", "course", "room", "check_in"]
        widgets = {"check_in": forms.DateInput(attrs={"type": "date"})}

    def clean_room(self):
        room = self.cleaned_data.get("room")
        if room and room.available_beds <= 0:
            current_room = self.instance.room if self.instance.pk else None
            if room != current_room:
                raise forms.ValidationError("This room is already full. Choose a room with an available bed.")
        return room


class RoomForm(StyledModelForm):
    class Meta:
        model = Room
        fields = ["number", "room_type", "capacity", "monthly_fee"]


class BookingRequestForm(StyledModelForm):
    class Meta:
        model = BookingRequest
        fields = ["name", "student_id", "email", "phone", "course"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].required = True
        self.fields["phone"].required = True
        self.fields["course"].required = True

    def clean_student_id(self):
        student_id = self.cleaned_data["student_id"]
        if Resident.objects.filter(student_id__iexact=student_id).exists():
            raise forms.ValidationError("This student ID is already registered.")
        if BookingRequest.objects.filter(
            student_id__iexact=student_id,
            status=BookingRequest.STATUS_PENDING,
        ).exists():
            raise forms.ValidationError("A room request for this student ID is already awaiting review.")
        return student_id


class FeePlanForm(forms.Form):
    plan_months = forms.TypedChoiceField(
        label="Stay plan",
        choices=BookingPayment.PLAN_CHOICES,
        coerce=int,
        widget=forms.RadioSelect,
    )
    payment_percent = forms.TypedChoiceField(
        label="Payment option",
        choices=BookingPayment.PAYMENT_PERCENT_CHOICES,
        coerce=int,
        initial=100,
        widget=forms.RadioSelect,
    )


class UPIReferenceForm(forms.Form):
    transaction_reference = forms.CharField(
        label="UPI transaction ID / UTR",
        min_length=6,
        max_length=100,
        strip=True,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "autocomplete": "off",
            "placeholder": "Enter the UPI reference from your payment app",
        }),
    )

    def clean_transaction_reference(self):
        reference = self.cleaned_data["transaction_reference"].upper()
        if BookingPayment.objects.filter(transaction_reference=reference).exists():
            raise forms.ValidationError("This transaction reference has already been submitted.")
        return reference


class PaymentForm(StyledModelForm):
    class Meta:
        model = Payment
        fields = ["resident", "amount", "month", "status", "paid_on"]
        widgets = {
            "month": forms.DateInput(attrs={"type": "date"}),
            "paid_on": forms.DateInput(attrs={"type": "date"}),
        }

    def clean_month(self):
        month = self.cleaned_data.get("month")
        return month.replace(day=1) if month else month

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("status") == "paid" and not cleaned_data.get("paid_on"):
            cleaned_data["paid_on"] = cleaned_data.get("month")
        return cleaned_data
