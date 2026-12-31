import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from farm_core.models import Account, FolderMember, SbcAssignment, SbcAttempt


def clear_assignment(account):
    now = timezone.now()
    return SbcAssignment.objects.filter(
        account=account,
        state=SbcAssignment.STATE_ACTIVE,
    ).update(state=SbcAssignment.STATE_CLEARED, finished_at=now)


def clear_set_assignments(sbc_set, account_ids=None):
    now = timezone.now()
    query = SbcAssignment.objects.filter(
        sbc_set=sbc_set,
        state=SbcAssignment.STATE_ACTIVE,
    )
    if account_ids is not None:
        query = query.filter(account_id__in=account_ids)
    return query.update(state=SbcAssignment.STATE_CLEARED, finished_at=now)


def finish_assignment(account, assignment_id=None):
    with transaction.atomic():
        query = SbcAssignment.objects.select_for_update().filter(
            account=account,
            state=SbcAssignment.STATE_ACTIVE,
        )
        if assignment_id:
            query = query.filter(id=assignment_id)
        assignment = query.first()
        if assignment is None:
            return False
        _close_assignment(assignment, set_items(assignment.sbc_set))
    return True


def finish_collected(account, names):
    """Закрывает список, только если бот сдал всё, что в нём сейчас стоит."""
    with transaction.atomic():
        assignment = SbcAssignment.objects.select_for_update().filter(
            account=account,
            state=SbcAssignment.STATE_ACTIVE,
        ).first()
        if assignment is None:
            return False
        items = set_items(assignment.sbc_set)
        needed = {item['name'] for item in items if item['priority']}
        needed = needed or {item['name'] for item in items}
        left = sorted(needed - set(names))
        if left or not needed:
            logging.info(
                'Список СБЧ аккаунта %s не закрыт, бот не сдал: %s',
                account.email,
                ', '.join(left) or 'список пуст',
            )
            return False
        _close_assignment(assignment, items)
    logging.info('Аккаунт %s собрал весь список СБЧ, список закрыт', account.email)
    return True


def _close_assignment(assignment, items):
    assignment.state = SbcAssignment.STATE_FINISHED
    assignment.finished_at = timezone.now()
    assignment.finished_items = items
    assignment.save(update_fields=['state', 'finished_at', 'finished_items'])


def set_items(sbc_set):
    links = sbc_set.items.select_related('template').order_by('position', 'id')
    return [{'name': link.template.name, 'priority': link.priority} for link in links]


def resend_sets(account_ids):
    latest = {}
    query = SbcAssignment.objects.filter(
        account_id__in=account_ids,
    ).exclude(state=SbcAssignment.STATE_REPLACED).select_related('sbc_set')
    for assignment in query.order_by('id'):
        latest[assignment.account_id] = assignment
    grouped = {}
    for account_id, assignment in latest.items():
        # Снятый оператором список повторно не возвращаем.
        if assignment.state != SbcAssignment.STATE_CLEARED:
            grouped.setdefault(assignment.sbc_set_id, (assignment.sbc_set, []))[1].append(account_id)
    with transaction.atomic():
        for sbc_set, ids in grouped.values():
            assign_set_many(ids, sbc_set)
    return sum(len(ids) for _sbc_set, ids in grouped.values())


def assign_set(account, sbc_set, run=None):
    return assign_set_many([account.id], sbc_set, run=run)[0]


def assign_set_many(account_ids, sbc_set, run=None):
    now = timezone.now()
    with transaction.atomic():
        # Блокировка строк аккаунтов: одновременный старт папки не создаст второе активное назначение.
        locked_ids = list(
            Account.objects.select_for_update()
            .filter(id__in=account_ids)
            .order_by('id')
            .values_list('id', flat=True)
        )
        SbcAssignment.objects.filter(
            account_id__in=locked_ids,
            state=SbcAssignment.STATE_ACTIVE,
        ).update(state=SbcAssignment.STATE_REPLACED, finished_at=now)
        return SbcAssignment.objects.bulk_create([
            SbcAssignment(
                account_id=account_id,
                sbc_set=sbc_set,
                set_version=sbc_set.version,
                run=run,
                state=SbcAssignment.STATE_ACTIVE,
            )
            for account_id in locked_ids
        ])


def record_attempt(
    account,
    client_event_id,
    sbc_name,
    outcome,
    occurred_at,
    priority=False,
    reason='',
    challenge_id='',
    assignment=None,
    template=None,
):
    try:
        with transaction.atomic():
            return SbcAttempt.objects.create(
                account=account,
                client_event_id=client_event_id,
                sbc_name=sbc_name,
                outcome=outcome,
                occurred_at=occurred_at,
                priority=priority,
                reason=reason,
                challenge_id=challenge_id,
                assignment=assignment,
                template=template,
            ), True
    except IntegrityError:
        existing = SbcAttempt.objects.get(client_event_id=client_event_id)
        return existing, False


def attach_week_sbc(accounts, now=None):
    now = now or timezone.now()
    week = now - timedelta(days=7)
    ids = [account.id for account in accounts]
    names = {}
    for assignment in (
        SbcAssignment.objects.filter(
            account_id__in=ids,
            state=SbcAssignment.STATE_ACTIVE,
        ).select_related('sbc_set')
    ):
        names[assignment.account_id] = assignment.sbc_set.name
    last_by_name = {}
    tried = {}
    for attempt in SbcAttempt.objects.filter(
        account_id__in=ids,
        occurred_at__gte=week,
        outcome__in=(SbcAttempt.OUTCOME_COLLECTED, SbcAttempt.OUTCOME_FAILED),
    ).order_by('occurred_at', 'id'):
        if attempt.reason != SbcAttempt.REASON_DONE_ON_HUB:
            tried[attempt.account_id] = tried.get(attempt.account_id, 0) + 1
        key = (attempt.account_id, attempt.sbc_name)
        if last_by_name.get(key) != SbcAttempt.OUTCOME_COLLECTED:
            last_by_name[key] = attempt.outcome
    collected = {}
    failed = {}
    for (account_id, sbc_name), outcome in last_by_name.items():
        if outcome == SbcAttempt.OUTCOME_COLLECTED:
            collected.setdefault(account_id, []).append(sbc_name)
        elif outcome == SbcAttempt.OUTCOME_FAILED:
            failed.setdefault(account_id, []).append(sbc_name)
    for account in accounts:
        account.sbc_set_name = names.get(account.id) or ''
        account.sbc_tried = tried.get(account.id, 0)
        account.sbc_collected = collected.get(account.id, [])
        account.sbc_failed = failed.get(account.id, [])
    attach_folder_sets(accounts)
    return accounts


def attach_folder_sets(accounts):
    ids = [account.id for account in accounts]
    grouped = {}
    members = (
        FolderMember.objects.filter(account_id__in=ids, folder__sbc_set__isnull=False)
        .select_related('folder', 'folder__sbc_set')
        .order_by('folder__name')
    )
    for member in members:
        grouped.setdefault(member.account_id, []).append(member.folder)
    for account in accounts:
        account.folder_sets = grouped.get(account.id, [])
    return accounts
