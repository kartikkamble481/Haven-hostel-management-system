# Haven Hostel

A responsive Django app for managing hostel residents, room capacity, room requests, and monthly fee records. Its initial floor plan contains 25 four-sharing rooms (101–125, 100 beds total), a main hall, admin office, gym, computer lab, and mess/kitchen.

Student room requests follow four steps: choose a room, enter student details and select a fee/payment plan, pay online or choose cash at the hostel, then view payment status. The details step offers a regular one-month plan and discounted 3-, 6-, and 12-month plans. Students can pay 50% now and the remaining 50% at check-in, or pay 100% upfront. Fee plans and hostel rules stay off the room-selection page.

## Run locally

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Open `http://127.0.0.1:8000/` and sign in with the administrator account you created. Use `/admin/` for Django's built-in administration. Students can browse the interactive floor plan at `/choose-room/` without signing in. Submitted UPI references appear in **Booking payments** in Django admin and in **Room requests**; admins must verify a payment before it confirms the booking and creates the resident.

The initial four-sharing rooms use an indicative rate of ₹7,500 per student/month. Plans are calculated from the selected room's rate: one month at the regular rate, or 5%, 10%, and 15% off for 3, 6, and 12 months. Local rates and meal inclusions vary. Update each actual room fee from **Rooms & beds** or Django admin before accepting payments. Room capacity and sharing type can also be adjusted by the hostel administrator.

### UPI QR and email setup

The app generates a local, amount-specific UPI QR after a student selects a plan and payment percentage. Set `HOSTEL_UPI_ID` to the hostel's recipient UPI ID and optionally set `HOSTEL_PAYEE_NAME` (defaults to `Haven Hostel`). The QR remains disabled until a real recipient UPI ID is configured. Students can scan the QR using Google Pay, PhonePe, Paytm, or another UPI app, then submit the transaction reference; QR payments cannot be verified automatically, so an admin must verify each reference before the room is confirmed or a success receipt is sent. The page also offers an installed UPI-app link. Debit-card processing is not enabled; it needs a configured payment gateway and merchant credentials.

Students may choose **Cash at hostel** instead. This creates a pending cash request; staff must record receipt in Django admin before the room is assigned and the confirmation email is sent. Selecting cash by itself does not confirm a booking.

For admin alerts and student receipts, configure these environment variables before starting Django: `HOSTEL_ADMIN_EMAIL`, `HOSTEL_SITE_URL`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, and `DEFAULT_FROM_EMAIL`. Keep SMTP credentials in environment variables, never in source code. After payment verification, the student receipt includes the amount received, plan total, UPI reference, check-in deadline, calculated checkout date, and any remaining balance.

The admin-only **Payments** page separates submitted payments awaiting confirmation from verified payments, shows payment methods, counts and partial balances due, and lets staff record the remaining balance when collected at check-in.

The checkout date is calculated from the resident's check-in date using calendar months (for example, a January 31 start ends on the last day of February). When a student arrives, update the check-in date in the resident's admin record if it differs from the payment date; the checkout date recalculates before the first renewal. During the final seven days, students can use the payment-status link in their receipt to record a checkout choice or choose a renewal plan and submit another UPI payment. Admin verification is required before a renewal extends the checkout date. Residents are not automatically checked out if they do not respond.

Run `python manage.py send_checkout_reminders` daily to email the admin once when an active resident's checkout date is within seven days. The command is safe to rerun and retries if an email could not be sent. For local Windows use, configure it in Task Scheduler with the Python executable as **Program/script**, `manage.py send_checkout_reminders` as **Add arguments**, and the project directory as **Start in**. Until SMTP is configured, the admin resident directory still shows each plan and checkout date.

The app uses SQLite by default. Before deploying, configure a strong `SECRET_KEY`, set `DEBUG = False`, and configure `ALLOWED_HOSTS` for your domain.
