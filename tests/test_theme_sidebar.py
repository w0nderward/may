"""Theme, bundled fonts, chart theme and the desktop sidebar (stage 4)."""
import re


def test_theme_assets_are_linked_and_served(auth_client):
    html = auth_client.get('/dashboard').text
    for asset in ('css/theme.css', 'css/sidebar.css', 'js/charts-theme.js'):
        assert asset in html, asset
        assert auth_client.get('/static/' + asset).status_code == 200, asset


def test_bundled_fonts_exist_and_are_licensed(auth_client):
    css = auth_client.get('/static/css/theme.css').text
    for font in re.findall(r'url\(\.\./fonts/([^)]+)\)', css):
        assert auth_client.get('/static/fonts/' + font).status_code == 200, font
    for licence in ('OFL-Inter.txt', 'OFL-JetBrainsMono.txt'):
        assert auth_client.get('/static/fonts/' + licence).status_code == 200


def test_chart_theme_loads_after_the_page_scripts(auth_client):
    html = auth_client.get('/dashboard').text
    assert html.index('chart.umd.min.js') < html.index('js/charts-theme.js')


def test_sidebar_lists_the_visible_pages_and_hides_the_top_bar(auth_client):
    html = auth_client.get('/dashboard').text
    assert 'data-sidebar' in html
    side = html.split('data-sidebar')[1].split('</aside>')[0]
    assert '/fuel/' in side and '/vehicles/' in side
    assert re.search(r'<nav class="lg:hidden ', html)


def test_sidebar_follows_menu_settings(auth_client, test_user):
    from app import db
    side = lambda: auth_client.get('/dashboard').text.split('data-sidebar')[1].split('</aside>')[0]
    assert '/notes/' in side()
    test_user.show_menu_notes = False
    db.session.commit()
    assert '/notes/' not in side()


def test_sidebar_marks_the_current_page(auth_client):
    side = auth_client.get('/fuel/').text.split('data-sidebar')[1].split('</aside>')[0]
    assert re.search(r'href="/fuel/" class="side__link is-active" aria-current="page"', side)


def test_installed_app_leaves_room_for_the_status_bar(auth_client):
    assert 'viewport-fit=cover' in auth_client.get('/dashboard').text
    assert 'env(safe-area-inset-top' in auth_client.get('/static/css/theme.css').text
