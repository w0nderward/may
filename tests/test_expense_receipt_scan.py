"""Reading shop, date and total from a general receipt photo (local OCR only)."""
from datetime import date
from unittest.mock import patch

from app.services.receipt_ocr import parse_expense_receipt, ReceiptScanError

TODAY = date(2026, 12, 7)

TEXT = """JIFFY LUBE #1234
123 Main St
Tel 555-0100
12/05/2026 10:14
Oil change            49.99
Wiper blades          18.50
SUBTOTAL              68.49
TAX                    5.48
TOTAL                 73.97
VISA ****1234
"""


def test_reads_shop_date_and_total():
    found = parse_expense_receipt(TEXT, TODAY)
    assert found['vendor'] == 'JIFFY LUBE'
    assert found['date'] == '2026-12-05'
    assert found['cost'] == 73.97
    assert found['confidence'] == 'high'


def test_day_first_dates_and_month_names():
    assert parse_expense_receipt('SHOP\n25/11/2026\nTOTAL 5.00', TODAY)['date'] == '2026-11-25'
    assert parse_expense_receipt('SHOP\nDec 3, 2026\nTOTAL 5.00', TODAY)['date'] == '2026-12-03'
    assert parse_expense_receipt('SHOP\n2026-11-02\nTOTAL 5.00', TODAY)['date'] == '2026-11-02'


def test_future_or_impossible_dates_are_ignored():
    assert 'date' not in parse_expense_receipt('SHOP\n13/13/2026', TODAY)
    assert 'date' not in parse_expense_receipt('SHOP\n01/01/2031', TODAY)


def test_total_ignores_subtotal_and_tax_and_missing_figures_are_omitted():
    found = parse_expense_receipt('SUBTOTAL 10.00\nTAX 1.00\nTOTAL 11.00', TODAY)
    assert found['cost'] == 11.0
    assert parse_expense_receipt('nothing here 123', TODAY)['confidence'] == 'low'


def test_route_returns_the_figures(auth_client):
    fake = {'vendor': 'Shop', 'date': '2026-12-05', 'cost': 12.5, 'confidence': 'high', 'text': ''}
    with patch('app.services.receipt_ocr.scan_expense_receipt', return_value=fake):
        resp = auth_client.post('/expenses/scan', data={'photo': (__import__('io').BytesIO(b'x'), 'r.jpg')},
                                content_type='multipart/form-data')
    assert resp.status_code == 200
    assert resp.get_json()['cost'] == 12.5


def test_route_errors_are_clean(auth_client):
    assert auth_client.post('/expenses/scan').status_code == 400
    with patch('app.services.receipt_ocr.scan_expense_receipt', side_effect=ReceiptScanError('Too big')):
        resp = auth_client.post('/expenses/scan', data={'photo': (__import__('io').BytesIO(b'x'), 'r.jpg')},
                                content_type='multipart/form-data')
    assert resp.status_code == 422 and resp.get_json()['error'] == 'Too big'
