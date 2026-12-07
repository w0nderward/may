"""Form skin, input limits and the sticky action row (stage 3 of the restyle)."""
import re


def test_forms_stylesheet_is_linked_and_served(auth_client):
    html = auth_client.get('/dashboard').text
    assert 'css/forms.css' in html
    assert auth_client.get('/static/css/forms.css').status_code == 200


def test_fuel_form_number_fields_have_a_keypad_and_limits(auth_client, sample_vehicle):
    html = auth_client.get('/fuel/new').text
    for name, limit in (('odometer', '9999999'), ('volume', '10000'), ('price_per_unit', '1000000'),
                        ('total_cost', '1000000000')):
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
