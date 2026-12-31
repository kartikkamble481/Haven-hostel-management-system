import base64
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from urllib.parse import urlencode

import qrcode
import qrcode.image.svg
from django.conf import settings


def amount_for_payment(total: Decimal, payment_percent: int) -> Decimal:
    return (total * Decimal(payment_percent) / Decimal(100)).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )


def build_upi_uri(upi_id: str, payee_name: str, amount: Decimal, note: str) -> str:
    parameters = urlencode({
        "pa": upi_id,
        "pn": payee_name,
        "am": f"{amount:.2f}",
        "cu": "INR",
        "tn": note,
    })
    return f"upi://pay?{parameters}"


def create_upi_payment_uri(amount: Decimal, note: str) -> str:
    upi_id = settings.HOSTEL_UPI_ID.strip()
    if not upi_id:
        return ""
    return build_upi_uri(upi_id, settings.HOSTEL_PAYEE_NAME, amount, note)


def create_upi_qr_data_uri(amount: Decimal, note: str) -> str:
    payment_uri = create_upi_payment_uri(amount, note)
    if not payment_uri:
        return ""

    image = qrcode.make(
        payment_uri,
        image_factory=qrcode.image.svg.SvgPathImage,
    )
    stream = BytesIO()
    image.save(stream)
    encoded_image = base64.b64encode(stream.getvalue()).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded_image}"
