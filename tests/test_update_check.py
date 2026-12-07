"""The About page's update check follows this fork's own releases."""
from unittest.mock import patch, MagicMock

import app.routes.auth as auth


def _response(status, payload):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload
    return r


def _fake_get(release_sha):
    def fake(url, **kwargs):
        if url.endswith('/releases/latest'):
            return _response(200, {'tag_name': 'v0.47.2-w9', 'html_url': 'https://example.test/r',
                                   'body': '', 'published_at': None})
        if '/commits/v0.47.2-w9' in url:
            return _response(200, {'sha': release_sha})
        raise AssertionError(url)
    return fake


def test_default_repo_is_this_fork():
    assert auth.GITHUB_REPO == 'w0nderward/may'


def test_update_is_offered_when_the_release_is_another_commit(auth_client):
    with patch.object(auth, 'GIT_SHA', 'aaaaaaa'), patch.object(auth.requests, 'get', _fake_get('bbbbbbb1234')):
        data = auth_client.get('/auth/check-updates').get_json()
    assert data['success'] and data['update_available'] is True
    assert data['latest_version'] == '0.47.2-w9'


def test_no_update_when_running_the_release_commit(auth_client):
    with patch.object(auth, 'GIT_SHA', 'bbbbbbb'), patch.object(auth.requests, 'get', _fake_get('bbbbbbb1234')):
        data = auth_client.get('/auth/check-updates').get_json()
    assert data['update_available'] is False


def test_without_a_commit_the_version_number_decides(auth_client):
    with patch.object(auth, 'GIT_SHA', ''), patch.object(auth.requests, 'get', _fake_get('bbbbbbb1234')):
        data = auth_client.get('/auth/check-updates').get_json()
    assert data['update_available'] is False  # 0.47.2-w9 is not above 0.47.2
