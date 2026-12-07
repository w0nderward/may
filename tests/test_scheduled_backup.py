"""Scheduled backups: same ZIP as the export, kept per account, pruned, private."""
import io
import os
import zipfile
from datetime import timedelta

import pytest

from app import db
from app.models import AppSettings, User
from app.services import scheduled_backup as sb
from app.utils import utcnow


@pytest.fixture
def backup_dir(app, tmp_path):
    app.config['BACKUP_FOLDER'] = str(tmp_path)
    return tmp_path


def test_a_backup_is_the_same_zip_as_the_export(app, backup_dir, test_user, sample_vehicle):
    name = sb.create_backup(test_user)
    assert sb.FILENAME_RE.fullmatch(name)
    with zipfile.ZipFile(sb.backup_path(test_user, name)) as zf:
        assert {'data.json', 'manifest.json'} <= set(zf.namelist())


def test_export_route_still_returns_a_zip(auth_client, sample_vehicle):
    resp = auth_client.get('/api/export/backup')
    assert resp.status_code == 200 and resp.mimetype == 'application/zip'
    assert 'data.json' in zipfile.ZipFile(io.BytesIO(resp.data)).namelist()


def test_nothing_runs_while_the_schedule_is_off(app, backup_dir, test_user, sample_vehicle):
    assert sb.run_due() == 0
    assert sb.list_backups(test_user) == []


def test_due_copies_are_written_once_and_pruned(app, backup_dir, test_user, sample_vehicle):
    AppSettings.set(sb.SETTING_FREQUENCY, 'daily')
    AppSettings.set(sb.SETTING_KEEP, '2')
    now = utcnow()
    assert sb.run_due(now - timedelta(days=3)) == 1
    assert sb.run_due(now - timedelta(days=2)) == 1
    assert sb.run_due(now - timedelta(days=1)) == 1
    assert len(sb.list_backups(test_user)) == 2          # oldest pruned
    assert sb.run_due(now - timedelta(days=1, hours=-2)) == 0  # not due again yet


def test_accounts_without_vehicles_get_no_copy(app, backup_dir, test_user):
    AppSettings.set(sb.SETTING_FREQUENCY, 'daily')
    assert sb.run_due() == 0


def test_only_the_owner_can_download_or_delete(app, client, backup_dir, test_user, sample_vehicle):
    name = sb.create_backup(test_user)
    other = User(username='other', email='o@example.com')
    other.set_password('OtherPass123!')
    db.session.add(other)
    db.session.commit()
    client.post('/auth/login', data={'username': 'other', 'password': 'OtherPass123!'})
    assert client.get(f'/backups/{name}').status_code == 404
    assert client.post(f'/backups/{name}/delete').status_code == 404
    assert sb.backup_path(test_user, name)


def test_path_tricks_are_rejected(auth_client, backup_dir):
    assert auth_client.get('/backups/..%2Fetc%2Fpasswd').status_code == 404
    assert sb.backup_path(None, '../x.zip') is None


def test_settings_page_lists_backups_and_back_up_now_works(auth_client, backup_dir, test_user, sample_vehicle):
    resp = auth_client.post('/backups/now', follow_redirects=True)
    assert resp.status_code == 200
    assert len(sb.list_backups(test_user)) == 1
    page = auth_client.get('/auth/settings').get_data(as_text=True)
    assert 'Saved backups' in page and '/backups/glovebox_backup_' in page


def test_a_regular_account_cannot_change_the_schedule(auth_client, backup_dir):
    auth_client.post('/backups/schedule', data={'backup_frequency': 'daily', 'backup_keep': '5'})
    assert sb.get_frequency() == 'off'


def test_an_admin_can_change_the_schedule(admin_client, backup_dir):
    admin_client.post('/backups/schedule', data={'backup_frequency': 'weekly', 'backup_keep': '5'})
    assert sb.get_frequency() == 'weekly' and sb.get_keep() == 5
    admin_client.post('/backups/schedule', data={'backup_frequency': 'weekly', 'backup_keep': '99'})
    assert sb.get_keep() == 5


def test_deleting_an_account_removes_its_copies(app, admin_client, backup_dir, test_user, sample_vehicle):
    sb.create_backup(test_user)
    folder = sb.user_folder(test_user)
    assert os.path.isdir(folder)
    admin_client.post(f'/auth/users/{test_user.id}/delete')
    assert not os.path.exists(folder)
