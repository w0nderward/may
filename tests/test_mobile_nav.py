"""The phone tab bar and its sheets (partials/mobile_nav.html)."""
from app import db


def _more_sheet(html):
    return html.split('id="sheet-more"')[1]


def test_tab_bar_replaces_the_hamburger_menu(auth_client):
    html = auth_client.get('/dashboard').text
    assert 'class="tabbar sm:hidden"' in html
    assert 'data-sheet-open="sheet-more"' in html
    assert 'id="mobile-menu"' not in html
    assert 'id="mobile-menu-button"' not in html


def test_tab_bar_keeps_the_notification_bell_in_the_top_bar(auth_client):
    html = auth_client.get('/dashboard').text
    assert 'data-notification-bell' in html


def test_add_sheet_links_fuel_to_the_quick_entry_page(auth_client, sample_vehicle):
    html = auth_client.get(f'/vehicles/{sample_vehicle.id}').text
    sheet = html.split('id="sheet-add"')[1].split('id="sheet-more"')[0]
    assert f'/fuel/quick?vehicle_id={sample_vehicle.id}' in sheet
    assert 'data-quick-fuel-fab' in sheet


def test_fuel_shortcut_marker_follows_the_setting(auth_client, test_user):
    test_user.show_quick_fab = False
    db.session.commit()
    html = auth_client.get('/dashboard').text
    assert 'data-quick-fuel-fab' not in html
    assert '/fuel/quick' in html.split('id="sheet-add"')[1].split('id="sheet-more"')[0]


def test_hidden_menu_items_are_left_out_of_the_more_sheet(auth_client, test_user):
    html = auth_client.get('/dashboard').text
    assert '/notes/' in _more_sheet(html)
    test_user.show_menu_notes = False
    db.session.commit()
    html = auth_client.get('/dashboard').text
    assert '/notes/' not in _more_sheet(html)


def test_more_sheet_has_search_settings_and_logout(auth_client):
    sheet = _more_sheet(auth_client.get('/dashboard').text)
    for label in ('Search', 'Settings', 'Logout'):
        assert f'aria-label="{label}"' in sheet


def test_tab_bar_assets_are_served(auth_client):
    assert auth_client.get('/static/css/mobile-nav.css').status_code == 200
    assert auth_client.get('/static/js/mobile-nav.js').status_code == 200


def test_every_navigation_icon_is_drawn(auth_client):
    """A page whose icon is missing in the tab bar, sheets or sidebar shows a blank."""
    import re
    html = auth_client.get('/dashboard').text
    parts = [html.split('<nav class="tabbar')[1].split('</nav>')[0],
             html.split('id="sheet-more"')[1],
             html.split('data-sidebar')[1].split('</aside>')[0]]
    for part in parts:
        paths = re.findall(r'<path d="([^"]*)"', part)
        assert paths and all(p.strip() for p in paths)
