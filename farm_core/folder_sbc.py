import logging

from django.db import transaction
from django.utils import timezone

from farm_core.models import Folder, SbcAssignment, SbcSet, SbcSetItem, SbcTemplate
from farm_core.sbc import assign_set_many, clear_set_assignments

logger = logging.getLogger(__name__)


def folder_sbc_view(folder, accounts):
    current = folder.sbc_set
    chosen = _set_links(current)
    templates = {item.id: item for item in SbcTemplate.objects.order_by('name')}
    rows = [
        {'template': templates[template_id], 'chosen': True, 'priority': priority}
        for template_id, priority in chosen.items()
    ]
    rows += [
        {'template': template, 'chosen': False, 'priority': False}
        for template in templates.values()
        if template.id not in chosen
    ]
    assigned = 0
    if current is not None:
        assigned = SbcAssignment.objects.filter(
            sbc_set=current,
            account_id__in=[account.id for account in accounts],
            state=SbcAssignment.STATE_ACTIVE,
        ).count()
    return {
        'rows': rows,
        'set': current,
        'own': current is not None and current.own_folder_id == folder.id,
        'assigned': assigned,
    }


def parse_sbc_choice(values):
    chosen = {}
    for value in values or []:
        template_id, _separator, priority = str(value).partition(':')
        if template_id.isdecimal() and priority in ('0', '1'):
            chosen[int(template_id)] = priority == '1'
    known = set(SbcTemplate.objects.filter(id__in=chosen).values_list('id', flat=True))
    return {key: priority for key, priority in chosen.items() if key in known}


def save_folder_sbc(folder, chosen):
    with transaction.atomic():
        locked = Folder.objects.select_for_update().get(id=folder.id)
        if chosen:
            _store_choice(locked, chosen)
            message = 'СБЧ папки сохранены: %s' % len(chosen)
        else:
            message = _detach(locked)
    folder.refresh_from_db(fields=['sbc_set'])
    return message


def send_folder_sbc(folder, chosen):
    if not chosen:
        return 'Выберите хотя бы одну СБЧ'
    with transaction.atomic():
        locked = Folder.objects.select_for_update().get(id=folder.id)
        sbc_set = _store_choice(locked, chosen)
        account_ids = set(locked.members.values_list('account_id', flat=True))
        assign_set_many(account_ids, sbc_set)
    folder.refresh_from_db(fields=['sbc_set'])
    if not account_ids:
        return 'СБЧ папки сохранены, но в папке нет аккаунтов'
    logger.info(
        'СБЧ папки «%s» отправлены на аккаунты: %s, СБЧ в списке: %s',
        locked.name,
        len(account_ids),
        len(chosen),
    )
    return 'СБЧ отправлены на все аккаунты папки: %s' % len(account_ids)


def send_bot_list(account, priority, entries, sent_at):
    """
    Список с панели бота. Приоритетный уходит на все аккаунты папки, как на старом сервере,
    остальные СБЧ складываются в общий список. Возвращает текст отказа или пустую строку.
    """
    with transaction.atomic():
        folder = None
        if priority:
            folder = _folder_for_list(account)
            if folder is None:
                return 'аккаунт не состоит ни в одной папке'
            folder = Folder.objects.select_for_update().get(id=folder.id)
            current = folder.sbc_set
        else:
            current = SbcSet.objects.select_for_update().filter(common=True).first()
        # Повтор того же события или список старше правки в пульте не должен её затереть.
        if current is not None and current.updated_at >= sent_at:
            logger.info('Список СБЧ с бота %s устарел, оставляю «%s»', account.email, current.name)
            return ''
        chosen = _store_templates(entries, priority)
        if not chosen:
            return 'в списке нет СБЧ с именем'
        if folder is None:
            sbc_set = current or SbcSet.objects.create(name=_free_set_name('common'), common=True)
            _write_links(sbc_set, chosen)
        else:
            # Вкладка бота шлёт только приоритетные, неприоритетные папки остаются.
            kept = {key: False for key, value in _set_links(current).items() if not value}
            sbc_set = _store_choice(folder, {**kept, **chosen})
        sbc_set.version += 1
        sbc_set.save(update_fields=['version', 'updated_at'])
        if folder is None:
            logger.info('Общий список СБЧ с бота %s: %s', account.email, len(chosen))
            return ''
        account_ids = set(folder.members.values_list('account_id', flat=True))
        created = assign_set_many(account_ids, sbc_set)
        # Список мог ждать в очереди бота: сдачи после отправки относятся уже к нему.
        SbcAssignment.objects.filter(id__in=[item.id for item in created]).update(
            assigned_at=min(sent_at, timezone.now()),
        )
    logger.info(
        'Список СБЧ с бота %s отправлен на папку «%s»: аккаунтов %s, СБЧ %s',
        account.email,
        folder.name,
        len(account_ids),
        len(chosen),
    )
    return ''


def _folder_for_list(account):
    folders = list(Folder.objects.filter(members__account=account).order_by('id'))
    for mark in ('sbc', 'playut'):
        matched = [folder for folder in folders if mark in folder.name.lower()]
        if matched:
            return matched[-1]
    return folders[0] if folders else None


def _store_templates(entries, priority):
    chosen = {}
    for entry in entries:
        sbc = entry.get('sbc') if isinstance(entry, dict) else None
        if not isinstance(sbc, dict):
            continue
        data = sbc.get('data') if isinstance(sbc.get('data'), dict) else {}
        name = str(sbc.get('name') or data.get('name') or '').strip()[:200]
        if not name:
            continue
        times = data.get('timesPerDay')
        times = times if isinstance(times, int) and 0 <= times <= 99 else 0
        template, created = SbcTemplate.objects.select_for_update().get_or_create(
            name=name,
            defaults={'payload': entry, 'times_per_day': times},
        )
        if not created and template.payload != entry:
            template.payload = entry
            template.times_per_day = times
            template.version += 1
            template.save(update_fields=['payload', 'times_per_day', 'version', 'updated_at'])
        chosen[template.id] = priority
    return chosen


def _set_links(sbc_set):
    if sbc_set is None:
        return {}
    links = sbc_set.items.order_by('position', 'id')
    return dict(links.values_list('template_id', 'priority'))


def _store_choice(folder, chosen):
    current = folder.sbc_set
    if current is not None and _set_links(current) == chosen:
        return current
    own = SbcSet.objects.filter(own_folder=folder).first()
    if own is None:
        own = SbcSet.objects.create(name=_free_name(folder), own_folder=folder)
    _write_links(own, chosen)
    if folder.sbc_set_id != own.id:
        folder.sbc_set = own
        folder.save(update_fields=['sbc_set'])
    return own


def _write_links(sbc_set, chosen):
    links = _set_links(sbc_set)
    if links == chosen:
        return
    sbc_set.items.exclude(template_id__in=chosen).delete()
    kept = [template_id for template_id in links if template_id in chosen]
    added = [template_id for template_id in chosen if template_id not in links]
    for position, template_id in enumerate(kept + added):
        SbcSetItem.objects.update_or_create(
            sbc_set=sbc_set,
            template_id=template_id,
            defaults={'priority': chosen[template_id], 'position': position},
        )
    sbc_set.version += 1
    sbc_set.save(update_fields=['version', 'updated_at'])
    logger.info('Список СБЧ «%s» записан, версия %s', sbc_set.name, sbc_set.version)


def _detach(folder):
    current = folder.sbc_set
    if current is None:
        return 'У папки нет СБЧ'
    account_ids = list(folder.members.values_list('account_id', flat=True))
    cleared = clear_set_assignments(current, account_ids)
    folder.sbc_set = None
    folder.save(update_fields=['sbc_set'])
    logger.info('СБЧ сняты с папки «%s», аккаунтов: %s', folder.name, cleared)
    return 'СБЧ сняты с папки, аккаунтов: %s' % cleared


def _free_name(folder):
    return _free_set_name('Папка: %s' % folder.name)


def _free_set_name(base):
    name = base
    number = 2
    while SbcSet.objects.filter(name=name).exists():
        name = '%s (%s)' % (base, number)
        number += 1
    return name
