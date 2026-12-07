"""Form skin, input limits and the sticky action row (stage 3 of the restyle)."""
import re


def test_forms_stylesheet_is_linked_and_served(auth_client):
    html = auth_client.get('/dashboard').text
    assert 'css/forms.css' in html
    assert auth_client.get('/static/css/forms.css').status_code == 200


def test_fuel_form_number_fields_have_a_keypad_and_limits(auth_client, sample_vehicle):
    html = auth_client.get('/fuel/new').text
    for name, limit in (('odometer', '9999999'), ('volume', '10000'), ('price_per_unit', '1000000'),
                        ('total_cost', '100000000')):
        tag = re.search(r'<input type="number" name="%s"[^>]*>' % name, html, re.S).group(0)
        assert 'inputmode="decimal"' in tag, name
        assert 'max="%s"' % limit in tag, name


def test_quick_fuel_form_has_limits_too(auth_client, sample_vehicle):
    html = auth_client.get('/fuel/quick').text
    for name in ('odometer', 'volume', 'price_per_unit', 'total_cost'):
        tag = re.search(r'<input type="number" name="%s"[^>]*>' % name, html, re.S).group(0)
        assert ' max="' in tag, name


def test_form_action_rows_are_marked_for_the_sticky_bar(auth_client, sample_vehicle):
    for path in ('/fuel/new', '/expenses/new', '/trips/new'):
        assert 'class="form-actions ' in auth_client.get(path).text, path


def test_edit_rejects_out_of_range_numbers_on_the_server(auth_client, sample_fuel_log):
    """The browser limits are a convenience; the server enforces them too."""
    from app import db
    base = {'date': '2024-01-15', 'odometer': '10500', 'volume': '42.0',
            'price_per_unit': '1.55', 'total_cost': '65.1', 'sales_tax': '8.46',
            'is_full_tank': 'on'}
    for field, bad in (('volume', '10001'), ('price_per_unit', '1000001'),
                       ('total_cost', '100000001'), ('sales_tax', '100000001'),
                       ('discount_per_unit', '-1'), ('volume', 'abc')):
        form = dict(base, **{field: bad})
        resp = auth_client.post(f'/fuel/{sample_fuel_log.id}/edit', data=form, follow_redirects=True)
        assert resp.status_code == 200
        db.session.refresh(sample_fuel_log)
        assert sample_fuel_log.odometer == 10000.0, (field, bad)
        assert sample_fuel_log.volume == 40.0, (field, bad)
