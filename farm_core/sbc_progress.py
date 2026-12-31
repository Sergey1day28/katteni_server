from collections import Counter
from datetime import timedelta

from django.db.models import DateTimeField, F, Max, OuterRef, Subquery
from django.utils import timezone

from farm_core.models import BotSession, RunEntry, SbcAssignment, SbcAttempt
from farm_core.sbc import set_items

STATE_COLLECTED = 'collected'
STATE_FAILED = 'failed'
STATE_MISSING = 'missing'
STATE_WAITING = 'waiting'

STATES = (
    (STATE_COLLECTED, 'Собрана'),
    (STATE_FAILED, 'Не смог'),
    (STATE_WAITING, 'Не пробовал'),
    (STATE_MISSING, 'Нет на хабе'),
)

PERIOD_CURRENT = 'current'
PERIOD_WEEK = 'week'
PERIOD_ALL = 'all'

PERIODS = (
    (PERIOD_CURRENT, 'С последней отправки'),
    (PERIOD_WEEK, 'За 7 дней'),
    (PERIOD_ALL, 'За всё время'),
)

MODE_ANY = 'any'
MODE_NONE = 'none'
MODE_ALL = 'all'

MODES = (
    (MODE_ANY, 'Не собрал хотя бы одну'),
    (MODE_NONE, 'Не собрал ни одной'),
    (MODE_ALL, 'Все аккаунты'),
)

SORTS = (
    ('left', 'Больше несобранных'),
    ('reason', 'По причине'),
    ('last', 'Давно не пробовали'),
    ('balance', 'По балансу'),
    ('email', 'По email'),
)

REASON_OTHER = 'other'

# Ключ, название группы и начало текста, который присылает бот.
FAIL_REASONS = (
    ('slots', 'Не заполнены позиции', ('Не все позиции заполнены',)),
    ('rules', 'Не соблюдены условия', ('Все позиции заполнены, но',)),
    ('score', 'Не хватает очков', ('Очки:',)),
    ('solver', 'Солвер не дал решения', ('солвер не дал', 'лимит попыток солвера')),
    ('session', 'Ошибка 495', ('495',)),
    ('timeout', 'Таймаут', ('таймаут',)),
    ('coins', 'Не хватает монет', ('не хватает монет',)),
    ('market', 'Кончились запросы рынка', ('окно TM',)),
    ('squad', 'Состав не получен', ('состав не получен',)),
    (REASON_OTHER, 'Другая ошибка', ()),
)

WAIT_REASONS = (
    ('not_opened', 'Не открывался'),
    ('open_failed', 'Не открылся'),
    ('queue', 'Ждёт открытия'),
    ('opened_now', 'Сейчас открыт'),
    ('run_stopped', 'Круг остановлен до открытия'),
    ('not_reached', 'Заходил, но не дошёл'),
    ('skipped', 'Бот пропустил'),
)

REASON_TITLES = dict(
    [(key, title) for key, title, _starts in FAIL_REASONS]
    + list(WAIT_REASONS)
    + [('hub', 'Нет на хабе')]
)


def load_progress(account_ids, period=PERIOD_CURRENT, now=None):
    now = now or timezone.now()
    ids = list(account_ids)
    week = now - timedelta(days=7)
    rounds = _rounds(ids) if period == PERIOD_CURRENT else {}
    since = {}
    if period != PERIOD_ALL:
        since = {account_id: week for account_id in ids}
        since.update({account_id: item['since'] for account_id, item in rounds.items()})
    cells = {account_id: {} for account_id in ids}
    for account_id, item in rounds.items():
        for row in item['items']:
            cells[account_id][row['name']] = _cell(account_id, row['name'], row['priority'], True)
    _apply_attempts(cells, ids, since)
    if period == PERIOD_CURRENT:
        _apply_earlier(cells, ids)
    _explain_waiting(cells, since)
    result = {}
    for account_id, by_name in cells.items():
        rows = sorted(by_name.values(), key=lambda cell: (not cell['priority'], cell['name']))
        result[account_id] = [_finish_cell(cell) for cell in rows]
    return result


def summarize(cells):
    grouped = {}
    for cell in cells:
        row = grouped.setdefault(cell['name'], {
            'name': cell['name'],
            'priority': False,
            'total': 0,
            'reasons': Counter(),
            **{state: 0 for state, _title in STATES},
        })
        row['priority'] = row['priority'] or cell['priority']
        row['total'] += 1
        row[cell['state']] += 1
        if cell['state'] == STATE_FAILED:
            row['reasons'][cell['reason_title']] += 1
    rows = sorted(grouped.values(), key=lambda row: (not row['priority'], row['name']))
    for row in rows:
        common = row.pop('reasons').most_common(1)
        row['top_reason'] = common[0][0] if common else ''
    return rows


def select_accounts(accounts, progress, names=None, mode=MODE_ANY, state='', reason='', sort='left'):
    rows = []
    for account in accounts:
        cells = [
            cell for cell in progress.get(account.id, [])
            if names is None or cell['name'] in names
        ]
        done = [cell for cell in cells if cell['state'] == STATE_COLLECTED]
        left = [cell for cell in cells if cell['state'] != STATE_COLLECTED]
        if not cells or not _mode_matches(mode, done, left):
            continue
        if (state or reason) and not any(_cell_matches(cell, state, reason) for cell in cells):
            continue
        times = [cell['last_at'] for cell in cells if cell['last_at']]
        rows.append({
            'account': account,
            'done': done,
            'left': left,
            'total': len(cells),
            'last_at': max(times) if times else None,
        })
    return _sorted_rows(rows, sort)


def attempt_history(account, limit=50):
    titles = {
        SbcAttempt.OUTCOME_COLLECTED: 'Собрана',
        SbcAttempt.OUTCOME_FAILED: 'Не смог',
        SbcAttempt.OUTCOME_MISSING: 'Нет на хабе',
        SbcAttempt.OUTCOME_SKIPPED: 'Не пробовал',
    }
    return [
        {
            'at': item.occurred_at,
            'name': item.sbc_name,
            'title': titles.get(item.outcome, item.outcome),
            'collected': item.outcome == SbcAttempt.OUTCOME_COLLECTED,
            'reason': item.reason,
        }
        for item in SbcAttempt.objects.filter(account=account).order_by('-occurred_at', '-id')[:limit]
    ]


def progress_matrix(accounts, progress):
    names = {}
    for account in accounts:
        for cell in progress.get(account.id, []):
            names[cell['name']] = names.get(cell['name'], False) or cell['priority']
    columns = sorted(names, key=lambda name: (not names[name], name))
    rows = []
    for account in accounts:
        by_name = {cell['name']: cell for cell in progress.get(account.id, [])}
        if by_name:
            rows.append({'account': account, 'cells': [by_name.get(name) for name in columns]})
    return {'columns': columns, 'rows': rows}


def reason_key(text):
    for key, _title, starts in FAIL_REASONS:
        if any(text.startswith(start) for start in starts):
            return key
    return REASON_OTHER


def _rounds(ids):
    latest = {}
    query = SbcAssignment.objects.filter(account_id__in=ids).exclude(
        state=SbcAssignment.STATE_REPLACED,
    ).select_related('sbc_set')
    for assignment in query.order_by('id'):
        latest[assignment.account_id] = assignment
    live = {}
    rounds = {}
    for account_id, assignment in latest.items():
        if assignment.state == SbcAssignment.STATE_CLEARED:
            rounds[account_id] = {'since': assignment.finished_at, 'items': []}
            continue
        items = assignment.finished_items
        if assignment.state == SbcAssignment.STATE_ACTIVE:
            if assignment.sbc_set_id not in live:
                live[assignment.sbc_set_id] = set_items(assignment.sbc_set)
            items = live[assignment.sbc_set_id]
        rounds[account_id] = {'since': assignment.assigned_at, 'items': items}
    return rounds


def _cell(account_id, name, priority, assigned):
    return {
        'account_id': account_id,
        'name': name,
        'priority': priority,
        'assigned': assigned,
        'state': STATE_WAITING,
        'reason': '',
        'reason_key': '',
        'tries': 0,
        'submits': 0,
        'last_at': None,
        'collected_at': None,
        'before_at': None,
    }


def _apply_attempts(cells, ids, since):
    query = SbcAttempt.objects.filter(account_id__in=ids)
    if since:
        query = query.filter(occurred_at__gte=min(since.values()))
    for attempt in query.order_by('occurred_at', 'id').iterator():
        start = since.get(attempt.account_id)
        if start is not None and attempt.occurred_at < start:
            continue
        by_name = cells[attempt.account_id]
        cell = by_name.get(attempt.sbc_name)
        if cell is None:
            cell = _cell(attempt.account_id, attempt.sbc_name, attempt.priority, False)
            by_name[attempt.sbc_name] = cell
        if not cell['assigned']:
            cell['priority'] = attempt.priority
        _apply_attempt(cell, attempt)


def _apply_attempt(cell, attempt):
    if attempt.outcome == SbcAttempt.OUTCOME_SKIPPED:
        if cell['state'] == STATE_WAITING:
            cell['reason'] = attempt.reason
            cell['reason_key'] = 'skipped'
        return
    cell['last_at'] = attempt.occurred_at
    if attempt.outcome == SbcAttempt.OUTCOME_COLLECTED:
        if attempt.reason != SbcAttempt.REASON_DONE_ON_HUB:
            cell['tries'] += 1
            cell['submits'] += 1
        if cell['state'] != STATE_COLLECTED:
            cell['collected_at'] = attempt.occurred_at
        cell['state'] = STATE_COLLECTED
        cell['reason'] = ''
        cell['reason_key'] = ''
        return
    if attempt.outcome == SbcAttempt.OUTCOME_FAILED:
        cell['tries'] += 1
    if cell['state'] == STATE_COLLECTED:
        return
    if attempt.outcome == SbcAttempt.OUTCOME_MISSING:
        cell['state'] = STATE_MISSING
        cell['reason'] = ''
        cell['reason_key'] = 'hub'
        return
    cell['state'] = STATE_FAILED
    cell['reason'] = attempt.reason or 'причина не пришла'
    cell['reason_key'] = reason_key(attempt.reason)


def _apply_earlier(cells, ids):
    started = SbcAssignment.objects.filter(
        account_id=OuterRef('account_id'),
    ).exclude(state=SbcAssignment.STATE_REPLACED).order_by('-id').values('assigned_at')[:1]
    query = (
        SbcAttempt.objects.filter(account_id__in=ids, outcome=SbcAttempt.OUTCOME_COLLECTED)
        .annotate(started=Subquery(started, output_field=DateTimeField()))
        .filter(occurred_at__lt=F('started'))
        .order_by()
        .values('account_id', 'sbc_name')
        .annotate(last_at=Max('occurred_at'))
    )
    for row in query:
        cell = cells[row['account_id']].get(row['sbc_name'])
        if cell is not None and cell['assigned']:
            cell['before_at'] = row['last_at']


def _explain_waiting(cells, since):
    ids = [
        account_id for account_id, by_name in cells.items()
        if any(cell['state'] == STATE_WAITING and not cell['reason_key'] for cell in by_name.values())
    ]
    if not ids:
        return
    entries = {}
    for entry in RunEntry.objects.filter(account_id__in=ids).select_related('run').order_by('id'):
        moment = entry.closed_at or entry.confirmed_at or entry.queued_at or entry.run.started_at
        if since.get(entry.account_id) is None or moment >= since[entry.account_id]:
            entries[entry.account_id] = entry
    seen = dict(
        BotSession.objects.filter(account_id__in=ids)
        .order_by()
        .values_list('account_id')
        .annotate(last_at=Max('last_seen_at'))
    )
    for account_id in ids:
        start = since.get(account_id)
        visited = account_id in seen and (start is None or seen[account_id] >= start)
        # Попытка по любой СБЧ тоже доказывает, что аккаунт заходил.
        visited = visited or any(
            cell['last_at'] or cell['reason_key'] == 'skipped' for cell in cells[account_id].values()
        )
        key, text = _waiting_reason(entries.get(account_id), visited)
        for cell in cells[account_id].values():
            if cell['state'] == STATE_WAITING and not cell['reason_key']:
                cell['reason_key'] = key
                cell['reason'] = text


def _waiting_reason(entry, visited):
    key = 'not_reached' if visited else 'not_opened'
    detail = ''
    if entry is not None:
        if entry.state == RunEntry.STATE_FAILED:
            key = 'open_failed'
            detail = entry.error_text
        elif entry.state in (RunEntry.STATE_WAITING, RunEntry.STATE_QUEUED):
            key = 'queue'
        elif entry.state == RunEntry.STATE_OPENED:
            key = 'opened_now'
        elif entry.state == RunEntry.STATE_CANCELLED and not entry.confirmed_at and not visited:
            key = 'run_stopped'
        elif entry.state != RunEntry.STATE_CANCELLED or entry.confirmed_at:
            key = 'not_reached'
    title = REASON_TITLES[key]
    return key, '%s: %s' % (title, detail) if detail else title


def _finish_cell(cell):
    cell['state_title'] = dict(STATES)[cell['state']]
    cell['reason_title'] = REASON_TITLES.get(cell['reason_key'], '')
    cell['why'] = cell['reason'] or cell['state_title']
    return cell


def _mode_matches(mode, done, left):
    if mode == MODE_ALL:
        return True
    if mode == MODE_NONE:
        return not done
    return bool(left)


def _cell_matches(cell, state, reason):
    if state and cell['state'] != state:
        return False
    return not reason or cell['reason_key'] == reason


def _sorted_rows(rows, sort):
    rows.sort(key=lambda row: ((row['account'].email or '').lower(), row['account'].id))
    if sort == 'left':
        rows.sort(key=lambda row: -len(row['left']))
    elif sort == 'reason':
        rows.sort(key=lambda row: row['left'][0]['why'] if row['left'] else '\uffff')
    elif sort == 'last':
        rows.sort(key=lambda row: (row['last_at'] is not None, row['last_at'] or 0))
    elif sort == 'balance':
        rows.sort(key=lambda row: -row['account'].balance)
    return rows
