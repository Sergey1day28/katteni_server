import ipaddress
import logging

from django.db import IntegrityError, transaction

from farm_core.models import TrafficUse


def clean_traffic_ip(value):
    text = str(value or '').strip()
    if not text:
        return None
    try:
        ipaddress.ip_address(text)
    except ValueError:
        logging.info('Адрес трафика не распознан: %s', text)
        return None
    return text


def record_traffic_use(account, client_event_id, action, nbytes, day, occurred_at, ip):
    address = clean_traffic_ip(ip)
    try:
        with transaction.atomic():
            row = TrafficUse.objects.create(
                account=account,
                client_event_id=client_event_id,
                date=day,
                at=occurred_at,
                action=action,
                bytes=nbytes,
                ip=address,
            )
    except IntegrityError:
        logging.info('Трафик %s уже записан', client_event_id)
        return TrafficUse.objects.get(client_event_id=client_event_id), False
    logging.info(
        'Трафик записан: %s, %s байт, %s',
        action,
        nbytes,
        address or 'без адреса',
    )
    return row, True
