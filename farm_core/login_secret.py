import logging

import pyotp

from farm_core.models import Account


def totp_code(secret):
    """Код входа по TOTP. Пустая строка, если ключа нет или он не читается."""
    if secret is None:
        return ''
    seed = ''.join((secret.totp_seed or '').split())
    if not seed:
        return ''
    try:
        return pyotp.TOTP(seed).now()
    except Exception:
        logging.warning('Не удалось посчитать код входа по TOTP')
        return ''


def login_gaps():
    """Аккаунты с email и без бана, которым бот не сможет ввести пароль или код."""
    accounts = (
        Account.objects.filter(ban=False)
        .exclude(email__isnull=True)
        .exclude(email='')
        .select_related('login_secret')
        .order_by('email')
    )
    gaps = []
    for account in accounts:
        secret = getattr(account, 'login_secret', None)
        missing = []
        if secret is None or not (secret.ea_password or '').strip():
            missing.append('нет пароля')
        if secret is None or not (secret.totp_seed or '').strip():
            missing.append('нет TOTP')
        elif not totp_code(secret):
            missing.append('TOTP не читается')
        if missing:
            gaps.append({'email': account.email, 'missing': ', '.join(missing)})
    return gaps
