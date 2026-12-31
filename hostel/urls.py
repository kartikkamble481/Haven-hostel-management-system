from django.urls import path

from . import views


urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("residents/", views.residents, name="residents"),
    path("residents/add/", views.add_resident, name="add_resident"),
    path("rooms/", views.rooms, name="rooms"),
    path("rooms/add/", views.add_room, name="add_room"),
    path("choose-room/", views.choose_room, name="choose_room"),
    path("choose-room/<int:room_id>/", views.request_room, name="request_room"),
    path("choose-room/<int:room_id>/upi-payment/", views.pay_room_fee, name="pay_room_fee"),
    path("payment-status/<uuid:token>/", views.payment_status, name="payment_status"),
    path("payment-status/<uuid:token>/departure/", views.set_departure_intent, name="set_departure_intent"),
    path("payment-status/<uuid:token>/renew/", views.renewal_payment, name="renewal_payment"),
    path("payment-status/<uuid:token>/renew/payment/", views.renewal_qr_payment, name="renewal_qr_payment"),
    path("requests/", views.booking_requests, name="booking_requests"),
    path("requests/<int:request_id>/approve/", views.approve_booking, name="approve_booking"),
    path("requests/<int:request_id>/decline/", views.decline_booking, name="decline_booking"),
    path("payments/", views.payments, name="payments"),
    path("payments/<int:payment_id>/mark-balance-paid/", views.mark_balance_paid, name="mark_balance_paid"),
    path("payments/add/", views.add_payment, name="add_payment"),
]
