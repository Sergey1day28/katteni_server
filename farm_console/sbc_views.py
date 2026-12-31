import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import QueryDict
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from farm_core.agent_queue import open_accounts
from farm_core.folder_filter import default_filter, folder_accounts, replace_members
from farm_core.mode_catalog import default_folder_modes, modes_to_text
from farm_core.models import Account, Folder, SbcSet
from farm_core.sbc import resend_sets
from farm_core.sbc_progress import (
    FAIL_REASONS,
    MODE_ALL,
    MODE_ANY,
    MODES,
    PERIOD_CURRENT,
    PERIODS,
    SORTS,
    STATE_COLLECTED,
    STATE_FAILED,
    STATE_MISSING,
    STATE_WAITING,
    STATES,
    WAIT_REASONS,
    load_progress,
    select_accounts,
    summarize,
)

logger = logging.getLogger(__name__)


@login_required
@require_http_methods(['GET', 'POST'])
def sbc_page(request):
    if request.method == 'POST':
        messages.info(request, _run_selected(request))
        return redirect(request.get_full_path())
    folder = _by_id(Folder, request.GET.get('folder'))
    period = _choice(request.GET.get('period'), PERIODS, PERIOD_CURRENT)
    mode = _choice(request.GET.get('mode'), MODES, MODE_ANY)
    state = _choice(request.GET.get('state'), STATES, '')
    reasons = [(key, title) for key, title, _starts in FAIL_REASONS] + list(WAIT_REASONS)
    reason = _choice(request.GET.get('reason'), reasons, '')
    sort = _choice(request.GET.get('sort'), SORTS, 'left')
    accounts = folder_accounts(folder) if folder else list(Account.objects.order_by('email', 'id'))
    progress = load_progress([account.id for account in accounts], period)
    summary = summarize(cell for cells in progress.values() for cell in cells)
    chosen_set = _by_id(SbcSet, request.GET.get('set'))
    picked = [name for name in request.GET.getlist('sbc') if name]
    priority = request.GET.get('priority') == '1'
    names = _chosen_names(summary, picked, chosen_set, priority)
    rows = select_accounts(accounts, progress, names, mode, state, reason, sort)
    for row in summary:
        row['links'] = _summary_links(row, period, folder)
    return render(request, 'farm_console/sbc.html', {
        'summary': summary,
        'rows': rows,
        'names': sorted({row['name'] for row in summary} | set(picked)),
        'picked': picked,
        'priority': priority,
        'chosen_set': chosen_set,
        'chosen_folder': folder,
        'period': period,
        'mode': mode,
        'state': state,
        'reason': reason,
        'sort': sort,
        'periods': PERIODS,
        'modes': MODES,
        'states': STATES,
        'reasons': reasons,
        'sorts': SORTS,
        'sets': SbcSet.objects.order_by('name'),
        'folders': Folder.objects.order_by('name'),
    })


def _run_selected(request):
    ids = [int(value) for value in request.POST.getlist('account_id') if value.isdecimal()]
    accounts = list(Account.objects.filter(id__in=ids).order_by('email', 'id'))
    if not accounts:
        return 'Ничего не выбрано'
    action = request.POST.get('action')
    if action == 'open':
        _opened, text = open_accounts([account.id for account in accounts])
        return text
    if action == 'resend':
        sent = resend_sets([account.id for account in accounts])
        logger.info('СБЧ отправлены повторно, аккаунтов: %s из %s', sent, len(accounts))
        text = 'СБЧ отправлены повторно: %s' % sent
        if sent < len(accounts):
            text += '. Без списка СБЧ, пропущены: %s' % (len(accounts) - sent)
        return text
    if action == 'folder':
        folder = _create_folder(request.POST.get('name'), accounts)
        return 'Создана папка «%s», аккаунтов: %s' % (folder.name, folder.members.count())
    return 'Неизвестное действие'


def _create_folder(raw_name, accounts):
    base = (raw_name or '').strip()[:90] or 'Не собрали СБЧ'
    name = base
    number = 2
    while Folder.objects.filter(name=name).exists():
        name = '%s (%s)' % (base, number)
        number += 1
    modes = default_folder_modes()
    folder = Folder.objects.create(
        name=name,
        filter=default_filter(),
        refresh_on_start=True,
        modes=modes,
        modes_text=modes_to_text(modes),
    )
    replace_members(folder, accounts)
    logger.info('Создана папка «%s» из отбора СБЧ, аккаунтов: %s', name, len(accounts))
    return folder


def _chosen_names(summary, picked, chosen_set, priority):
    names = None
    if picked or chosen_set:
        names = set(picked)
        if chosen_set:
            names |= set(chosen_set.items.values_list('template__name', flat=True))
    if priority:
        important = {row['name'] for row in summary if row['priority']}
        names = important if names is None else names & important
    return names


def _summary_links(row, period, folder):
    links = {'total': _link(row['name'], period, folder)}
    for state in (STATE_COLLECTED, STATE_FAILED, STATE_WAITING, STATE_MISSING):
        links[state] = _link(row['name'], period, folder, state)
    return links


def _link(name, period, folder, state=''):
    query = QueryDict(mutable=True)
    query['period'] = period
    query['sbc'] = name
    query['mode'] = MODE_ALL
    if folder:
        query['folder'] = folder.id
    if state:
        query['state'] = state
    return '?%s#accounts' % query.urlencode()


def _choice(value, options, default):
    return value if value in {item[0] for item in options} else default


def _by_id(model, value):
    if not value or not value.isdecimal():
        return None
    return model.objects.filter(id=value).first()
