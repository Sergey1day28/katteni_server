import logging

from django.db import IntegrityError, transaction

from farm_core.models import AccountDailySummary, DailyAction, SbcAttempt
from farm_core.sbc import record_attempt
from farm_core.traffic import clean_traffic_ip

logger = logging.getLogger(__name__)

KIND_COLUMNS = {
    'login': 'traffic_login',
    'club': 'traffic_club',
    'preview_pack': 'traffic_preview',
    'sbc': 'traffic_sbc',
    'packs': 'traffic_packs',
    'snipe': 'traffic_snipe',
    'items': 'traffic_items',
}

KIND_LABELS = {
    'login': 'Вход и загрузка',
    'club': 'Клуб',
    'preview_pack': 'Пак предпросмотра',
    'sbc': 'СБЧ',
    'packs': 'Паки',
    'snipe': 'Снайп',
    'items': 'Разбор карт',
    'objectives': 'Задания',
    'sell': 'Продажа',
    'transfer': 'Трансфер',
    'misc': 'Прочее',
}

BUCKETS = (
    'traffic_login',
    'traffic_club',
    'traffic_preview',
    'traffic_sbc',
    'traffic_packs',
    'traffic_snipe',
    'traffic_items',
    'traffic_misc',
)


def megabytes(value):
    return round((int(value or 0)) / 1048576, 2)


def mb_text(value):
    return '%.2f' % megabytes(value)


def attributed_bytes(summary):
    return sum(int(getattr(summary, name) or 0) for name in BUCKETS)


def unattributed_bytes(summary):
    return max(0, int(summary.total_traffic_bytes or 0) - attributed_bytes(summary))


def record_day_action(account, client_event_id, data, day, occurred_at):
    payload = data if isinstance(data, dict) else {}
    kind = str(payload.get('kind') or 'misc').strip()[:32] or 'misc'
    cards = clean_cards(payload.get('cards'))
    untradeable = _whole(payload.get('untradeable_count'))
    total_cards = len(cards) + untradeable
    traffic = _whole(payload.get('traffic_bytes'))
    total = _whole(payload.get('total_day_bytes'))
    searches = _whole(payload.get('market_searches'))
    try:
        with transaction.atomic():
            action = DailyAction.objects.create(
                account=account,
                client_event_id=client_event_id,
                date=day,
                at=occurred_at,
                kind=kind,
                status=str(payload.get('status') or '')[:64],
                traffic_bytes=traffic,
                market_searches=searches,
                card_count=total_cards,
                payload={
                    'cards': cards,
                    'untradeable_count': untradeable,
                    'outcome': str(payload.get('outcome') or '')[:64],
                    'bought': payload.get('bought') is True,
                    'summary_price': _whole(payload.get('summary_price')),
                    'pack_price': _whole(payload.get('pack_price')),
                    'coins': _optional_int(payload.get('coins')),
                    'attempts': clean_attempts(payload.get('attempts')),
                },
            )
            summary = _locked_summary(account, day)
            _apply_summary(summary, action, payload, total)
            summary.save()
    except IntegrityError:
        logger.info('Действие суток %s уже записано', client_event_id)
        return DailyAction.objects.get(client_event_id=client_event_id), False
    if payload.get('attempts_reported') is not True:
        _record_sbc_attempts(account, client_event_id, action.payload.get('attempts') or [], occurred_at)
    logger.info(
        'Сутки %s: %s, карт %s (продаваемых %s, непродаваемых %s), трафик %s байт',
        account.email,
        KIND_LABELS.get(kind, kind),
        total_cards,
        len(cards),
        untradeable,
        traffic,
    )
    return action, True


def load_day(day, email=''):
    query = AccountDailySummary.objects.filter(date=day).select_related('account')
    needle = (email or '').strip()
    if needle:
        query = query.filter(account__email__icontains=needle)
    summaries = list(query.order_by('-total_traffic_bytes', 'account__email', 'account_id'))
    ids = [row.account_id for row in summaries]
    grouped = {}
    if ids:
        for action in DailyAction.objects.filter(date=day, account_id__in=ids).order_by('at', 'id'):
            grouped.setdefault(action.account_id, []).append(_action_row(action))
    rows = []
    for summary in summaries:
        gap = unattributed_bytes(summary)
        rows.append({
            'account': summary.account,
            'summary': summary,
            'actions': grouped.get(summary.account_id, []),
            'gap': gap,
            'gap_mb': mb_text(gap),
            'total_mb': mb_text(summary.total_traffic_bytes),
            'parts': _parts(summary),
        })
    return rows


def day_totals(rows):
    total = 0
    gap = 0
    cards = 0
    preview = 0
    bought = 0
    collected = 0
    failed = 0
    for row in rows:
        summary = row['summary']
        total += int(summary.total_traffic_bytes or 0)
        gap += int(row['gap'] or 0)
        cards += int(summary.card_count or 0)
        preview += int(summary.preview_opened or 0)
        bought += int(summary.preview_bought or 0)
        collected += int(summary.sbc_collected or 0)
        failed += int(summary.sbc_failed or 0)
    return {
        'accounts': len(rows),
        'total_mb': mb_text(total),
        'gap_mb': mb_text(gap),
        'cards': cards,
        'preview': preview,
        'bought': bought,
        'collected': collected,
        'failed': failed,
    }


def clean_cards(raw):
    if not isinstance(raw, list):
        return []
    cards = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()
        if not name and item.get('id') in (None, ''):
            continue
        cards.append({
            'id': item.get('id'),
            'definition_id': item.get('definitionId') or item.get('definition_id'),
            'name': name[:80],
            'rating': _whole(item.get('rating')),
            'type': str(item.get('type') or '')[:32],
            'price': _whole(item.get('price')),
        })
    return cards


def clean_attempts(raw):
    if not isinstance(raw, list):
        return []
    attempts = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()
        if not name:
            continue
        outcome = item.get('outcome')
        if outcome not in (SbcAttempt.OUTCOME_COLLECTED, SbcAttempt.OUTCOME_FAILED):
            outcome = SbcAttempt.OUTCOME_FAILED
        attempts.append({
            'name': name[:200],
            'outcome': outcome,
            'priority': item.get('priority') is True,
            'reason': str(item.get('reason') or '')[:200],
            'challenge_id': str(item.get('challenge_id') or '')[:64],
        })
    return attempts


def _locked_summary(account, day):
    summary, _created = AccountDailySummary.objects.get_or_create(account=account, date=day)
    return AccountDailySummary.objects.select_for_update().get(pk=summary.pk)


def _apply_summary(summary, action, payload, total):
    column = KIND_COLUMNS.get(action.kind, 'traffic_misc')
    setattr(summary, column, int(getattr(summary, column) or 0) + int(action.traffic_bytes or 0))
    summary.total_traffic_bytes = max(
        int(summary.total_traffic_bytes or 0),
        total,
        attributed_bytes(summary),
    )
    summary.card_count = int(summary.card_count or 0) + int(action.card_count or 0)
    summary.market_searches = int(summary.market_searches or 0) + int(action.market_searches or 0)
    address = clean_traffic_ip(payload.get('ip'))
    if address:
        summary.last_ip = address
    coins = _optional_int(payload.get('coins'))
    if coins is not None:
        if summary.balance_start is None:
            summary.balance_start = coins
        summary.balance_end = coins
    if action.kind == 'login':
        summary.sessions_count = int(summary.sessions_count or 0) + 1
    if action.kind == 'club':
        summary.club_cards = max(int(summary.club_cards or 0), int(action.card_count or 0))
    if action.kind == 'preview_pack':
        summary.preview_opened = int(summary.preview_opened or 0) + 1
        if payload.get('bought') is True:
            summary.preview_bought = int(summary.preview_bought or 0) + 1
    if action.kind == 'packs':
        summary.packs_opened = int(summary.packs_opened or 0) + _whole(payload.get('packs_opened'))
    for attempt in action.payload.get('attempts') or []:
        if attempt.get('outcome') == SbcAttempt.OUTCOME_COLLECTED:
            summary.sbc_collected = int(summary.sbc_collected or 0) + 1
        else:
            summary.sbc_failed = int(summary.sbc_failed or 0) + 1


def _record_sbc_attempts(account, client_event_id, attempts, occurred_at):
    for index, attempt in enumerate(attempts):
        record_attempt(
            account,
            '%s:%s' % (client_event_id, index),
            attempt.get('name') or '',
            attempt.get('outcome') or SbcAttempt.OUTCOME_FAILED,
            occurred_at,
            priority=bool(attempt.get('priority')),
            reason=attempt.get('reason') or '',
            challenge_id=attempt.get('challenge_id') or '',
        )


def _action_row(action):
    payload = action.payload if isinstance(action.payload, dict) else {}
    cards = payload.get('cards') if isinstance(payload.get('cards'), list) else []
    tradeable = len(cards)
    untradeable = _whole(payload.get('untradeable_count'))
    extra = max(0, int(action.card_count or 0) - tradeable)
    if extra > untradeable:
        untradeable = extra
    return {
        'at': action.at,
        'kind': action.kind,
        'label': KIND_LABELS.get(action.kind, action.kind),
        'status': action.status,
        'mb': mb_text(action.traffic_bytes),
        'bytes': action.traffic_bytes,
        'cards': cards,
        'card_count': action.card_count,
        'tradeable_count': tradeable,
        'untradeable_count': untradeable,
        'bought': payload.get('bought') is True,
        'summary_price': payload.get('summary_price') or 0,
        'pack_price': payload.get('pack_price') or 0,
        'attempts': payload.get('attempts') or [],
    }


def _parts(summary):
    parts = []
    for key, label in (
        ('traffic_login', 'вход'),
        ('traffic_club', 'клуб'),
        ('traffic_preview', 'предпросмотр'),
        ('traffic_sbc', 'СБЧ'),
        ('traffic_packs', 'паки'),
        ('traffic_snipe', 'снайп'),
        ('traffic_items', 'разбор'),
        ('traffic_misc', 'прочее'),
    ):
        value = int(getattr(summary, key) or 0)
        if value:
            parts.append('%s %s МБ' % (label, mb_text(value)))
    return parts


def _whole(value):
    if isinstance(value, bool) or value in (None, ''):
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    if number < 0:
        return 0
    return number


def _optional_int(value):
    if isinstance(value, bool) or value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
