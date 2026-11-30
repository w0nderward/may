"""Web Push to phones and browsers, including iPhone Home Screen web apps
(iOS 16.4+).

The server signs each push with its own VAPID key pair, generated on first
use and kept in AppSettings, so nothing has to be configured.
"""
import base64
import json
import logging
import os

logger = logging.getLogger(__name__)

SETTING_PRIVATE = 'vapid_private_pem'
SETTING_PUBLIC = 'vapid_public_key'


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def generate_keys():
    """(private PEM, public key as base64url uncompressed point)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode('ascii')
    public = key.public_key().public_bytes(serialization.Encoding.X962,
                                           serialization.PublicFormat.UncompressedPoint)
    return pem, _b64url(public)


def get_keys():
    from app.models import AppSettings
    pem = AppSettings.get(SETTING_PRIVATE)
    public = AppSettings.get(SETTING_PUBLIC)
    if not pem or not public:
        pem, public = generate_keys()
        AppSettings.set(SETTING_PRIVATE, pem)
        AppSettings.set(SETTING_PUBLIC, public)
    return pem, public


def public_key():
    return get_keys()[1]


def _private_raw_b64(pem):
    """The private scalar as base64url, the form pywebpush accepts as a string."""
    from cryptography.hazmat.primitives import serialization
    key = serialization.load_pem_private_key(pem.encode('ascii'), password=None)
    return _b64url(key.private_numbers().private_value.to_bytes(32, 'big'))


def _subject():
    from app.models import User
    subject = os.environ.get('VAPID_SUBJECT')
    if subject:
        return subject
    admin = User.query.filter_by(is_admin=True).order_by(User.id).first()
    email = admin.email if admin and admin.email and '@' in admin.email else 'may@example.com'
    return f'mailto:{email}'


def send_to_user(user, title, message, url=None, badge=None, tag=None):
    """Push to every device the user enabled. Returns the number delivered.
    Subscriptions the push service says are gone are removed."""
    from app import db
    from app.models import PushSubscription
    from app.utils import utcnow

    subs = PushSubscription.query.filter_by(user_id=user.id).all()
    if not subs:
        return 0
    try:
        from pywebpush import webpush, WebPushException
    except ImportError:
        logger.warning('pywebpush is not installed; push notifications are off')
        return 0

    pem, _ = get_keys()
    private = _private_raw_b64(pem)
    payload = json.dumps({'title': title, 'body': message, 'url': url or '/',
                          'badge': badge, 'tag': tag})
    delivered = 0
    for sub in subs:
        try:
            webpush(
                subscription_info={'endpoint': sub.endpoint,
                                   'keys': {'p256dh': sub.p256dh, 'auth': sub.auth}},
                data=payload,
                vapid_private_key=private,
                vapid_claims={'sub': _subject()},
                ttl=24 * 3600,
                timeout=10,
            )
            sub.last_used_at = utcnow()
            delivered += 1
        except WebPushException as e:
            status = getattr(getattr(e, 'response', None), 'status_code', None)
            if status in (404, 410):
                logger.info('Push subscription %s expired; removing', sub.id)
                db.session.delete(sub)
            else:
                logger.warning('Push to subscription %s failed (%s): %s', sub.id, status, e)
        except Exception as e:  # network errors etc. must not break the caller
            logger.warning('Push to subscription %s failed: %s', sub.id, e)
    db.session.commit()
    return delivered
