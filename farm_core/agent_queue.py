import logging

from django.utils import timezone

from farm_core.models import Account, AgentCommand, Worker

logger = logging.getLogger(__name__)


def enqueue_open(worker, email, run=None, entry=None):
    return AgentCommand.objects.create(
        worker=worker,
        action=AgentCommand.ACTION_OPEN,
        email=email,
        run=run,
        entry=entry,
        state=AgentCommand.STATE_PENDING,
    )


def enqueue_close(worker, email, run=None):
    return AgentCommand.objects.create(
        worker=worker,
        action=AgentCommand.ACTION_CLOSE,
        email=email,
        run=run,
        state=AgentCommand.STATE_PENDING,
    )


def enqueue_stop_chrome(worker, run=None):
    return AgentCommand.objects.create(
        worker=worker,
        action=AgentCommand.ACTION_STOP,
        run=run,
        state=AgentCommand.STATE_PENDING,
    )


def pending_for(worker):
    return list(
        AgentCommand.objects.filter(
            worker=worker,
            state=AgentCommand.STATE_PENDING,
        ).order_by('created_at')
    )


def ack_command(command):
    if command.state != AgentCommand.STATE_PENDING:
        return command
    command.state = AgentCommand.STATE_ACKED
    command.acked_at = timezone.now()
    command.save(update_fields=['state', 'acked_at'])
    return command


def finish_command(command, state, error_text=''):
    if command.state in (AgentCommand.STATE_OPENED, AgentCommand.STATE_FAILED, AgentCommand.STATE_CANCELLED):
        return command
    if state not in (AgentCommand.STATE_OPENED, AgentCommand.STATE_FAILED):
        state = AgentCommand.STATE_FAILED
    command.state = state
    command.error_text = error_text or ''
    command.finished_at = timezone.now()
    command.save(update_fields=['state', 'error_text', 'finished_at'])
    return command


def cancel_pending(worker=None, run=None):
    query = AgentCommand.objects.filter(state=AgentCommand.STATE_PENDING)
    if worker is not None:
        query = query.filter(worker=worker)
    if run is not None:
        query = query.filter(run=run)
    return query.update(state=AgentCommand.STATE_CANCELLED, finished_at=timezone.now())


def open_accounts(account_ids):
    worker = default_worker()
    if worker is None:
        return False, 'ПК выключен'
    by_id = {account.id: account for account in Account.objects.filter(id__in=account_ids)}
    opened = []
    for account_id in account_ids:
        account = by_id.get(account_id)
        email = (account.email or '').strip() if account else ''
        if email:
            enqueue_open(worker, email)
            opened.append(email)
    if not opened:
        return False, 'Нет email для открытия'
    logger.info('Открытие аккаунтов с пульта: %s', opened)
    return True, 'Команда open поставлена: %s' % ', '.join(opened)


def default_worker():
    return Worker.objects.filter(enabled=True).order_by('id').first()
