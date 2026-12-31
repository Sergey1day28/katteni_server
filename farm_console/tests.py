import json
from datetime import time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone

from farm_core.models import (
    Account,
    AccountDailySummary,
    AccountProxy,
    AgentCommand,
    DailyAction,
    Folder,
    MarketFilter,
    MarketFilterList,
    SbcAssignment,
    SbcAttempt,
    SbcSet,
    SbcSetItem,
    SbcTemplate,
    Schedule,
    SnipeSettingsDoc,
    TrafficUse,
    Worker,
)
from farm_core.circle import start_folder
from farm_core.folder_filter import default_filter, replace_members
from farm_core.sbc import clear_assignment, resend_sets
from farm_core.tokens import hash_token


class ConsoleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('op', password='pass')
        Worker.objects.create(worker_id='this-pc', token_hash=hash_token('x'), enabled=True)
        Account.objects.create(ea_account_id=1, email='a@b.com')
        self.client.force_login(self.user)

    def test_экран_пк_ставит_open(self):
        response = self.client.post('/farm/pc/', {'action': 'open', 'email': 'a@b.com'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'a@b.com')
        self.assertContains(response, 'open')

    def test_экран_фермы_сохраняет_порог_зависания(self):
        previous = (
            getattr(settings, 'STALL_MINUTES', 5),
            getattr(settings, 'OPEN_GRACE_SEC', 120),
        )
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'farm.local.json'
            path.write_text(json.dumps({'stall_minutes': 5}), encoding='utf-8')
            try:
                with patch('farm_console.views.LOCAL_SETTINGS_PATH', path):
                    response = self.client.post('/farm/', {
                        'action': 'stall',
                        'stall_minutes': '7',
                        'silent_minutes': '3',
                    })
                saved = json.loads(path.read_text(encoding='utf-8'))
                page = self.client.get('/farm/')
            finally:
                settings.STALL_MINUTES = previous[0]
                settings.OPEN_GRACE_SEC = previous[1]
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Порог зависания сохранён')
        self.assertEqual(saved['stall_minutes'], 7)
        self.assertEqual(saved['open_grace_sec'], 180)
        self.assertNotIn('stall_kill_chrome', saved)
        self.assertNotIn('page_not_loaded_close', saved)
        self.assertNotContains(page, 'Гасить Chrome')
        self.assertNotContains(page, 'Закрывать профиль')
        self.assertContains(page, 'name="silent_minutes"')

    def test_карточка_папки_удаляет_папку(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        farm = self.client.get('/farm/')
        self.assertNotContains(farm, 'value="delete"')
        page = self.client.get('/farm/folders/%s/' % folder.id)
        self.assertContains(page, 'value="delete"')
        self.assertContains(page, 'Удалить')
        response = self.client.post('/farm/folders/%s/' % folder.id, {'action': 'delete'}, follow=True)
        self.assertRedirects(response, '/farm/folders/new/')
        self.assertContains(response, 'Папка удалена')
        self.assertFalse(Folder.objects.filter(id=folder.id).exists())
        self.assertTrue(Account.objects.filter(email='a@b.com').exists())

    def test_расписание_правится_и_время_24ч(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        created = self.client.post('/farm/schedule/', {
            'action': 'create',
            'name': 'утро',
            'folder_id': str(folder.id),
            'schedule_action': 'start',
            'days': ['0', '2'],
            'start_time': '09:30',
            'stop_time': '23:00',
            'enabled': '1',
        })
        self.assertEqual(created.status_code, 200)
        self.assertContains(created, 'Расписание создано')
        self.assertContains(created, '09:30')
        self.assertContains(created, '23:00')
        self.assertContains(created, 'пн')
        self.assertContains(created, 'ср')
        self.assertNotContains(created, 'p.m.')
        self.assertNotContains(created, 'a.m.')
        self.assertNotContains(created, 'type="time"')
        self.assertNotContains(created, 'гасить Chrome')
        self.assertContains(created, 'Кого открывать')
        self.assertContains(created, 'Распространить СБЧ на аккаунты')
        self.assertTrue(Schedule.objects.get(name='утро').kill_chrome_before)
        self.assertContains(created, 'schedule-summary')
        self.assertContains(created, '<th>Старт</th>')
        schedule = Schedule.objects.get(name='утро')
        saved = self.client.post('/farm/schedule/', {
            'action': 'save',
            'schedule_id': str(schedule.id),
            'name': 'вечер',
            'folder_id': str(folder.id),
            'schedule_action': 'continue',
            'days': ['1'],
            'start_time': '16:00',
            'stop_time': '22:15',
            'enabled': '1',
            'open_rule': 'uncollected_sbc',
            'assign_sbc': '1',
        })
        self.assertContains(saved, 'Расписание сохранено')
        schedule.refresh_from_db()
        self.assertEqual(schedule.name, 'вечер')
        self.assertEqual(schedule.action, Schedule.ACTION_CONTINUE)
        self.assertEqual(schedule.days, [1])
        self.assertEqual(schedule.start_time.strftime('%H:%M'), '16:00')
        self.assertEqual(schedule.stop_time.strftime('%H:%M'), '22:15')
        self.assertTrue(schedule.kill_chrome_before)
        self.assertEqual(schedule.open_rule, 'uncollected_sbc')
        self.assertTrue(schedule.assign_sbc)
        self.assertContains(saved, '16:00')
        self.assertContains(saved, 'value="save"')
        farm = self.client.get('/farm/')
        self.assertNotContains(farm, '16:00')
        self.assertNotContains(farm, 'Свои')
        deleted = self.client.post('/farm/schedule/', {
            'action': 'delete',
            'schedule_id': str(schedule.id),
        })
        self.assertContains(deleted, 'Расписание удалено')
        self.assertFalse(Schedule.objects.filter(id=schedule.id).exists())

    def test_расписание_дни_подпись(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        empty = self.client.post('/farm/schedule/', {
            'action': 'create',
            'name': 'пусто',
            'folder_id': str(folder.id),
            'schedule_action': 'start',
            'start_time': '09:00',
            'stop_time': '23:00',
            'enabled': '1',
        })
        self.assertContains(empty, '<td>нет дней</td>', html=True)
        all_days = self.client.post('/farm/schedule/', {
            'action': 'create',
            'name': 'все',
            'folder_id': str(folder.id),
            'schedule_action': 'start',
            'days': ['0', '1', '2', '3', '4', '5', '6'],
            'start_time': '10:00',
            'stop_time': '22:00',
            'enabled': '1',
        })
        self.assertContains(all_days, '<td>каждый день</td>', html=True)

    def test_аккаунты_видны(self):
        Account.objects.create(email='rich@x.com', balance=9000)
        Account.objects.create(email='poor@x.com', balance=10)
        response = self.client.get('/farm/accounts/')
        self.assertContains(response, 'a@b.com')
        self.assertNotContains(response, 'http-equiv="refresh"')
        self.assertNotContains(response, 'EA id')
        self.assertNotContains(response, '>Бан<')
        self.assertNotContains(response, '<th>Имя</th>')
        self.assertContains(response, '<details class="filter-add" id="accounts-search-panel">')
        self.assertContains(response, '<summary>Поиск</summary>')
        self.assertContains(response, '<details class="filter-add" open>', count=2)
        self.assertContains(response, '>Фильтр<')
        self.assertContains(response, 'data-filter-key="unlinked"')
        self.assertContains(response, 'data-filter-key="market_open"')
        self.assertContains(response, 'data-filter-key="sbc_assigned"')
        self.assertContains(response, 'Не собрали СБЧ')
        self.assertContains(response, 'id="email-query"')
        self.assertNotContains(response, 'id="email-search"')
        self.assertContains(response, '(рынок нет данных')
        self.assertContains(response, 'набор не назначен')
        self.assertContains(response, 'Открыть')
        self.assertContains(response, 'Открыть выбранные')
        self.assertContains(response, 'id="delete-selected"')
        self.assertContains(response, 'data-delete-url')
        self.assertContains(response, 'data-open-url')
        self.assertContains(response, 'Закрыть')
        self.assertContains(response, 'data-close-url')
        self.assertNotContains(response, 'data-filter-key="preview"')
        self.assertNotContains(response, 'data-filter-key="priority"')
        self.assertNotContains(response, 'data-filter-key="sbc_name"')
        self.assertNotContains(response, 'data-filter-key="nonpriority"')
        self.assertContains(response, '9\xa0000')
        html = response.content.decode('utf-8')
        self.assertLess(html.index('rich@x.com'), html.index('poor@x.com'))
        self.assertLess(html.index('poor@x.com'), html.index('a@b.com'))

    def test_папка_создаётся_без_фильтра(self):
        response = self.client.post('/farm/folders/new/', {'name': 'Свои'})
        self.assertEqual(response.status_code, 302)
        folder = Folder.objects.get(name='Свои')
        self.assertEqual(folder.filter, default_filter())
        self.assertEqual(folder.modes, [{'key': 'freeAccountSolving', 'value': None}])

    def test_страница_папок_показывает_список_и_форму(self):
        Folder.objects.create(name='Свои', filter=default_filter())
        response = self.client.get('/farm/folders/new/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '>Папки<')
        self.assertContains(response, 'Свои')
        self.assertContains(response, 'Новая папка')
        self.assertContains(response, 'name="name"')
        self.assertNotContains(response, '>Новая папка</a>')

    def test_главный_экран_запускает_круг(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter(), open_at_a_time=1)
        account = Account.objects.get(email='a@b.com')
        self.client.post(
            '/farm/folders/%s/' % folder.id,
            {'action': 'add_selected', 'account_id': str(account.id)},
        )
        response = self.client.post('/farm/', {'action': 'start', 'folder_id': str(folder.id)})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'команд')
        self.assertTrue(folder.runs.exists())

    def test_ферма_рисует_только_запущенный_скрипт(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter(), open_at_a_time=1)
        account = Account.objects.get(email='a@b.com')
        self.client.post(
            '/farm/folders/%s/' % folder.id,
            {'action': 'add_selected', 'account_id': str(account.id)},
        )
        morning = Schedule.objects.create(
            name='утро',
            folder=folder,
            days=[0, 1, 2, 3, 4, 5, 6],
            start_time=time(4, 17),
            stop_time=time(5, 18),
            enabled=True,
        )
        Schedule.objects.create(
            name='вечер',
            folder=folder,
            days=[0, 1, 2, 3, 4, 5, 6],
            start_time=time(19, 41),
            stop_time=time(20, 42),
            enabled=True,
        )
        idle = self.client.get('/farm/')
        self.assertContains(idle, 'нет активного открытия')
        self.assertNotContains(idle, 'Свои')
        self.assertNotContains(idle, '04:17')
        self.assertNotContains(idle, '19:41')
        start_folder(folder, started_by='schedule', schedule=morning)
        live = self.client.get('/farm/')
        self.assertContains(live, 'утро')
        self.assertContains(live, '04:17')
        self.assertNotContains(live, '19:41')

    def test_лимит_запросов_не_неизвестный_мод(self):
        folder = Folder.objects.create(
            name='test',
            filter=default_filter(),
            modes=[{'key': 'За  часа можно сделать запросов', 'value': '24650'}],
            modes_text='За 24 часа можно сделать запросов650+',
        )
        replace_members(folder, [Account.objects.get(email='a@b.com')])
        start_folder(folder, started_by='op')
        response = self.client.get('/farm/')
        self.assertContains(response, 'test')
        self.assertNotContains(response, 'неизвестный мод')

    def test_поиск_и_добавить_прикрепляет_аккаунты(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        account = Account.objects.get(email='a@b.com')
        account.market_open = True
        account.save(update_fields=['market_open'])
        found = self.client.post(
            '/farm/folders/%s/search/' % folder.id,
            {'filter_key': 'market_open'},
        )
        self.assertEqual(found.status_code, 200)
        self.assertContains(found, 'Выбрать все')
        self.assertContains(found, 'a@b.com')
        folder.refresh_from_db()
        self.assertEqual(folder.filter, default_filter())
        page = self.client.get('/farm/folders/%s/' % folder.id)
        self.assertContains(page, 'Выбрать все')
        self.assertContains(page, 'a@b.com')
        self.assertNotContains(page, 'Кого открывать')
        add = self.client.post(
            '/farm/folders/%s/' % folder.id,
            {'action': 'add_selected', 'account_id': str(account.id)},
        )
        self.assertEqual(add.status_code, 200)
        self.assertEqual(
            list(folder.members.values_list('account__email', flat=True)),
            ['a@b.com'],
        )
        self.assertContains(add, 'В папке')
        self.assertContains(add, 'рынок открыт')
        self.assertNotContains(add, 'без бана')
        self.assertContains(add, 'Снять все')

    def test_добавить_не_стирает_уже_в_папке(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        first = Account.objects.get(email='a@b.com')
        second = Account.objects.create(ea_account_id=2, email='c@d.com')
        self.client.post(
            '/farm/folders/%s/' % folder.id,
            {'action': 'add_selected', 'account_id': str(first.id)},
        )
        self.client.post(
            '/farm/folders/%s/' % folder.id,
            {'action': 'add_selected', 'account_id': str(second.id)},
        )
        emails = list(folder.members.values_list('account__email', flat=True).order_by('account__email'))
        self.assertEqual(emails, ['a@b.com', 'c@d.com'])
        again = self.client.post(
            '/farm/folders/%s/' % folder.id,
            {'action': 'add_selected', 'account_id': str(first.id)},
        )
        self.assertEqual(again.status_code, 200)
        self.assertEqual(folder.members.count(), 2)
        self.assertContains(again, 'В папку добавлено: 0')

    def test_добавить_тот_же_email_молча_пропускает(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        first = Account.objects.get(email='a@b.com')
        twin = Account.objects.create(ea_account_id=9, email='A@B.com', name='клон')
        self.client.post(
            '/farm/folders/%s/' % folder.id,
            {'action': 'add_selected', 'account_id': str(first.id)},
        )
        response = self.client.post(
            '/farm/folders/%s/' % folder.id,
            {'action': 'add_selected', 'account_id': str(twin.id)},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'В папку добавлено: 0')
        self.assertEqual(folder.members.count(), 1)
        self.assertEqual(folder.members.get().account_id, first.id)

    def test_снять_все_очищает_папку(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        account = Account.objects.get(email='a@b.com')
        account.ban = True
        account.market_open = False
        account.save(update_fields=['ban', 'market_open'])
        self.client.post(
            '/farm/folders/%s/' % folder.id,
            {'action': 'add_selected', 'account_id': str(account.id)},
        )
        page = self.client.get('/farm/folders/%s/' % folder.id)
        self.assertContains(page, 'рынок не открыт')
        self.assertContains(page, 'аккаунт забанен')
        self.assertNotContains(page, 'без бана')
        cleared = self.client.post(
            '/farm/folders/%s/' % folder.id,
            {'action': 'clear_members'},
        )
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(folder.members.count(), 0)
        self.assertContains(cleared, 'список пуст')

    def test_экран_папки_фильтр_локальный(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        page = self.client.get('/farm/folders/%s/' % folder.id)
        self.assertContains(page, '>Фильтр<')
        self.assertContains(page, 'Искать')
        self.assertContains(page, 'data-filter-key="unlinked"')
        self.assertContains(page, 'data-filter-key="market_open"')
        self.assertContains(page, 'id="email-query"')
        self.assertContains(page, 'id="email-search"')
        self.assertNotContains(page, 'data-filter-key="email"')
        self.assertNotContains(page, 'data-filter-key="preview"')
        self.assertNotContains(page, 'data-filter-key="priority"')
        self.assertNotContains(page, 'data-filter-key="sbc_assigned"')
        self.assertNotContains(page, 'data-filter-key="sbc_name"')
        self.assertNotContains(page, 'data-filter-key="nonpriority"')
        self.assertNotContains(page, 'Добрать паки')
        self.assertNotContains(page, 'Не собрал приоритет')
        self.assertNotContains(page, 'Добавить фильтр')
        self.assertNotContains(page, 'Сбросить фильтры')
        self.assertNotContains(page, 'name="filter_field"')
        self.assertNotContains(page, 'name="filter_op"')
        self.assertNotContains(page, 'name="add_filter"')

    def test_удаление_выбранных_аккаунтов(self):
        keep = Account.objects.get(email='a@b.com')
        drop = Account.objects.create(email='gone@x.com')
        response = self.client.post('/farm/accounts/delete/', {'account_id': [str(drop.id)]})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['ids'], [drop.id])
        self.assertFalse(Account.objects.filter(id=drop.id).exists())
        self.assertTrue(Account.objects.filter(id=keep.id).exists())
        empty = self.client.post('/farm/accounts/delete/', {})
        self.assertFalse(empty.json()['ok'])

    def test_поиск_по_email(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        Account.objects.create(email='other@x.com')
        found = self.client.post(
            '/farm/folders/%s/search/' % folder.id,
            {'email': 'a@b', 'filter_key': 'market_open'},
        )
        self.assertEqual(found.status_code, 200)
        self.assertContains(found, 'a@b.com')
        self.assertNotContains(found, 'other@x.com')
        self.assertContains(found, 'рынок нет данных')
        self.assertNotContains(found, 'без бана')

    def test_пустой_поиск_не_меняет_найденных(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        account = Account.objects.get(email='a@b.com')
        account.market_open = True
        account.save(update_fields=['market_open'])
        self.client.post(
            '/farm/folders/%s/search/' % folder.id,
            {'filter_key': 'market_open'},
        )
        empty = self.client.post('/farm/folders/%s/search/' % folder.id, {})
        self.assertEqual(empty.status_code, 204)
        page = self.client.get('/farm/folders/%s/' % folder.id)
        self.assertContains(page, 'a@b.com')
        self.assertContains(page, 'Выбрать все')

    def test_поиск_аккаунтов_не_собрали_сбч(self):
        assigned = Account.objects.get(email='a@b.com')
        assigned.market_open = True
        assigned.save(update_fields=['market_open'])
        Account.objects.create(email='other@x.com')
        sbc_set = SbcSet.objects.create(name='Общий')
        SbcAssignment.objects.create(account=assigned, sbc_set=sbc_set)
        now = timezone.now()
        SbcAttempt.objects.create(
            account=assigned,
            client_event_id='e1',
            sbc_name='Gold Upgrade',
            outcome=SbcAttempt.OUTCOME_FAILED,
            occurred_at=now,
            priority=True,
        )
        SbcAttempt.objects.create(
            account=assigned,
            client_event_id='e2',
            sbc_name='83 Rated',
            outcome=SbcAttempt.OUTCOME_COLLECTED,
            occurred_at=now,
        )
        found = self.client.post(
            '/farm/accounts/search/',
            {'filter_key': 'sbc_assigned'},
        )
        self.assertEqual(found.status_code, 200)
        self.assertContains(found, 'a@b.com')
        self.assertNotContains(found, 'other@x.com')
        self.assertContains(found, 'Общий')
        self.assertContains(found, 'попыток 2')
        self.assertContains(found, 'Gold Upgrade')
        self.assertContains(found, '83 Rated')
        self.assertContains(found, 'сданы')
        self.assertContains(found, 'не сданы')
        self.assertContains(found, 'рынок открыт')

    def test_поиск_аккаунтов_по_папке(self):
        inside = Account.objects.get(email='a@b.com')
        Account.objects.create(email='other@x.com')
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        Folder.objects.create(name='Чужие', filter=default_filter())
        replace_members(folder, [inside])
        page = self.client.get('/farm/accounts/')
        self.assertContains(page, '>Папка<')
        self.assertContains(page, 'data-filter-key="in_folder"')
        self.assertContains(page, 'data-filter-extra="%s"' % folder.id)
        self.assertContains(page, 'Свои')
        self.assertContains(page, 'Чужие')
        found = self.client.post('/farm/accounts/search/', {
            'filter_key': 'in_folder',
            'extra_in_folder': str(folder.id),
        })
        self.assertEqual(found.status_code, 200)
        self.assertContains(found, 'a@b.com')
        self.assertNotContains(found, 'other@x.com')
        empty = self.client.post('/farm/accounts/search/', {
            'filter_key': 'in_folder',
            'extra_in_folder': 'нет',
        })
        self.assertEqual(empty.status_code, 204)

    def test_поиск_аккаунтов_по_email(self):
        Account.objects.create(email='other@x.com')
        found = self.client.post(
            '/farm/accounts/search/',
            {'email': 'a@b', 'filter_key': 'sbc_assigned'},
        )
        self.assertEqual(found.status_code, 200)
        self.assertContains(found, 'a@b.com')
        self.assertNotContains(found, 'other@x.com')
        self.assertContains(found, 'рынок нет данных')
        self.assertContains(found, 'набор не назначен')

    def test_пустой_поиск_аккаунтов_не_меняет_список(self):
        empty = self.client.post('/farm/accounts/search/', {})
        self.assertEqual(empty.status_code, 204)

    def test_открытие_аккаунта_с_пульта(self):
        account = Account.objects.get(email='a@b.com')
        response = self.client.post(
            '/farm/accounts/open/',
            {'account_id': str(account.id)},
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['ok'])
        self.assertIn('a@b.com', body['message'])
        commands = list(AgentCommand.objects.filter(action=AgentCommand.ACTION_OPEN))
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0].email, 'a@b.com')
        self.assertIsNone(commands[0].run_id)
        self.assertFalse(
            AgentCommand.objects.filter(action=AgentCommand.ACTION_STOP).exists()
        )

    def test_открытие_выбранных_аккаунтов(self):
        first = Account.objects.get(email='a@b.com')
        other = Account.objects.create(email='other@x.com')
        response = self.client.post('/farm/accounts/open/', {
            'account_id': [str(first.id), str(other.id)],
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        emails = list(
            AgentCommand.objects.filter(action=AgentCommand.ACTION_OPEN)
            .values_list('email', flat=True)
        )
        self.assertEqual(sorted(emails), ['a@b.com', 'other@x.com'])

    def test_открытие_при_выключенном_пк(self):
        Worker.objects.update(enabled=False)
        account = Account.objects.get(email='a@b.com')
        response = self.client.post(
            '/farm/accounts/open/',
            {'account_id': str(account.id)},
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body['ok'])
        self.assertIn('ПК выключен', body['message'])
        self.assertFalse(AgentCommand.objects.exists())

    def test_закрытие_аккаунта_с_пульта(self):
        account = Account.objects.get(email='a@b.com')
        response = self.client.post(
            '/farm/accounts/close/',
            {'account_id': str(account.id)},
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['ok'])
        self.assertIn('a@b.com', body['message'])
        commands = list(AgentCommand.objects.filter(action=AgentCommand.ACTION_CLOSE))
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0].email, 'a@b.com')
        self.assertIsNone(commands[0].run_id)
        self.assertFalse(AgentCommand.objects.filter(action=AgentCommand.ACTION_OPEN).exists())

    def test_карточка_снимает_назначение_сбч(self):
        account = Account.objects.get(email='a@b.com')
        sbc_set = SbcSet.objects.create(name='Набор')
        SbcAssignment.objects.create(account=account, sbc_set=sbc_set)
        response = self.client.post(
            '/farm/accounts/%s/' % account.id,
            {'action': 'unassign'},
        )
        self.assertContains(response, 'Набор СБЧ снят')
        self.assertFalse(
            SbcAssignment.objects.filter(account=account, state=SbcAssignment.STATE_ACTIVE).exists()
        )

    def test_карточка_пишет_и_снимает_прокси(self):
        account = Account.objects.get(email='a@b.com')
        saved = self.client.post(
            '/farm/accounts/%s/' % account.id,
            {'action': 'save_proxy', 'proxy_line': '1.2.3.4:8000:user:pa:ss'},
        )
        self.assertContains(saved, 'Прокси записан')
        self.assertContains(saved, '1.2.3.4:8000:user:pa:ss')
        proxy = AccountProxy.objects.get(account=account)
        self.assertEqual((proxy.host, proxy.port, proxy.login, proxy.password), ('1.2.3.4', 8000, 'user', 'pa:ss'))
        bad = self.client.post(
            '/farm/accounts/%s/' % account.id,
            {'action': 'save_proxy', 'proxy_line': '1.2.3.4:нет'},
        )
        self.assertContains(bad, 'Прокси не записан')
        self.assertTrue(AccountProxy.objects.filter(account=account).exists())
        cleared = self.client.post(
            '/farm/accounts/%s/' % account.id,
            {'action': 'save_proxy', 'proxy_line': ''},
        )
        self.assertContains(cleared, 'Прокси снят')
        self.assertFalse(AccountProxy.objects.filter(account=account).exists())

    def test_карточка_галка_без_прокси_снимает_строку(self):
        account = Account.objects.get(email='a@b.com')
        AccountProxy.objects.create(account=account, host='1.2.3.4', port=8000, login='user', password='pa:ss')
        marked = self.client.post(
            '/farm/accounts/%s/' % account.id,
            {'action': 'save_proxy', 'proxy_line': '9.9.9.9:1:a:b', 'direct_egress': 'on'},
        )
        self.assertContains(marked, 'Аккаунт без прокси')
        self.assertContains(marked, 'name="direct_egress" value="on" checked')
        account.refresh_from_db()
        self.assertTrue(account.direct_egress)
        self.assertFalse(AccountProxy.objects.filter(account=account).exists())
        self.assertNotContains(marked, '9.9.9.9:1:a:b')
        restored = self.client.post(
            '/farm/accounts/%s/' % account.id,
            {'action': 'save_proxy', 'proxy_line': '1.2.3.4:8000:user:pa:ss'},
        )
        self.assertContains(restored, 'Прокси записан')
        account.refresh_from_db()
        self.assertFalse(account.direct_egress)
        self.assertTrue(AccountProxy.objects.filter(account=account).exists())

    def test_битая_строка_не_снимает_галку_без_прокси(self):
        account = Account.objects.get(email='a@b.com')
        account.direct_egress = True
        account.save(update_fields=['direct_egress'])
        bad = self.client.post(
            '/farm/accounts/%s/' % account.id,
            {'action': 'save_proxy', 'proxy_line': '1.2.3.4:нет'},
        )
        self.assertContains(bad, 'Прокси не записан')
        account.refresh_from_db()
        self.assertTrue(account.direct_egress)

    def _api(self, route, payload):
        return self.client.post(
            '/api/v1/%s' % route,
            data=json.dumps(payload),
            content_type='application/json',
        )

    def test_форма_настроек_снайпа_пишет_preferences(self):
        SnipeSettingsDoc.write(json.dumps({
            'mode': 'manual',
            'preferences': {'requestPauseFrom': 1, 'extraFlag': 7},
        }), updated_by='op')
        response = self.client.post('/farm/filters/', {
            'action': 'save_snipe_form',
            'pause_from': '700',
            'pause_to': '900',
            'time_from': '19:59',
            'time_to': '07:00',
            'long_pause': '60',
            'requests_before_pause': '50',
            'purchases_stop': '0',
            'result_stop': '22',
            'market': 'below',
            'change_min_bin': '1',
            'auto_sell': '1',
            'filters_from_server': '1',
        })
        self.assertContains(response, 'Настройки снайпа сохранены')
        self.assertContains(response, 'value="700"')
        doc = SnipeSettingsDoc.current()
        self.assertEqual(doc.version, 2)
        preferences = json.loads(doc.payload)['preferences']
        self.assertEqual(preferences['requestPauseFrom'], 700)
        self.assertEqual(preferences['timeSnipeFrom'], 19)
        self.assertEqual(preferences['timeSnipeFromMin'], 59)
        self.assertEqual(preferences['marketPrice'], 'below')
        self.assertEqual(preferences['changeMinBin'], 1)
        self.assertEqual(preferences['changeFilters'], 0)
        self.assertEqual(preferences['extraFlag'], 7)
        fresh = self._api('session/start', {
            'email': 'a@b.com',
            'client': {'engine': 'core-v2', 'version': '1', 'known_modes': []},
            'snipe_settings_version': 0,
        })
        self.assertTrue(fresh.json()['ok'])
        delivered = fresh.json()['data']['snipe_settings']
        self.assertEqual(delivered['version'], 2)
        self.assertEqual(json.loads(delivered['payload'])['preferences']['requestPauseFrom'], 700)
        again = self._api('session/start', {
            'email': 'a@b.com',
            'client': {'engine': 'core-v2', 'version': '1', 'known_modes': []},
            'snipe_settings_version': 2,
        })
        self.assertIsNone(again.json()['data']['snipe_settings'])

    def test_правка_строки_рынка_не_затирает_соседей(self):
        keep = MarketFilter.objects.create(
            title='keep',
            payload={'title': 'keep', 'value': {'minBuy': 1}, 'market': 'equal', 'changeMinBin': False},
            position=1,
        )
        edit = MarketFilter.objects.create(
            title='edit',
            payload={'title': 'edit', 'value': {'minBuy': 9}, 'market': 'equal', 'changeMinBin': False},
            position=0,
        )
        response = self.client.post('/farm/filters/', {
            'action': 'save_market',
            'filter_id': str(edit.id),
            'position': '5',
            'market': 'below',
            'change_min_bin': '1',
            'enabled': '1',
        })
        self.assertContains(response, 'Фильтр «edit» сохранён')
        keep.refresh_from_db()
        edit.refresh_from_db()
        self.assertEqual(keep.payload['value']['minBuy'], 1)
        self.assertEqual(keep.payload['market'], 'equal')
        self.assertEqual(edit.payload['market'], 'below')
        self.assertTrue(edit.payload['changeMinBin'])
        self.assertEqual(edit.payload['value']['minBuy'], 9)
        self.assertEqual(edit.position, 5)
        self.assertGreater(MarketFilterList.objects.get(pk=1).version, 1)
        listed = self._api('market/filters', {})
        titles = [item['title'] for item in listed.json()['data']['items']]
        self.assertEqual(titles, ['keep', 'edit'])
        self.assertEqual(listed.json()['data']['items'][1]['payload']['market'], 'below')
        self.client.post('/farm/filters/', {
            'action': 'save_market',
            'filter_id': str(edit.id),
            'position': '5',
            'market': 'below',
        })
        listed = self._api('market/filters', {})
        titles = [item['title'] for item in listed.json()['data']['items']]
        self.assertEqual(titles, ['keep'])

    def test_правка_рейтинга_сбч_видна_в_списке(self):
        payload = {
            'sbc': {
                'name': 'Gold',
                'data': {
                    'filters': [{
                        'name': 'ST',
                        'ruName': 'Нап',
                        'rating': {'min': 75, 'max': 83},
                        'futBinPercent': 90,
                        'title': 'лига',
                    }],
                },
            },
        }
        template = SbcTemplate.objects.create(name='Gold', payload=payload, version=1)
        first = SbcSet.objects.create(name='Свои', version=1)
        second = SbcSet.objects.create(name='Чужие', version=1)
        SbcSetItem.objects.create(sbc_set=first, template=template, priority=True, position=0)
        SbcSetItem.objects.create(sbc_set=second, template=template, priority=False, position=0)
        account = Account.objects.get(email='a@b.com')
        SbcAssignment.objects.create(account=account, sbc_set=first)
        response = self.client.post('/farm/filters/', {
            'action': 'save_sbc',
            'set_id': str(first.id),
            'template_id': str(template.id),
            'slot_count': '1',
            'min-0': '81',
            'max-0': '84',
            'percent-0': '90',
            'priority': '1',
            'maxRatingForSolver': '82',
            'crystalOverflow': '50',
        })
        self.assertContains(response, 'Плитка «Gold» сохранена')
        self.assertContains(response, 'Чужие')
        self.assertContains(response, 'value="81"')
        template.refresh_from_db()
        self.assertEqual(template.version, 2)
        self.assertEqual(template.payload['sbc']['data']['filters'][0]['rating']['min'], 81)
        self.assertEqual(template.payload['sbc']['data']['filters'][0]['title'], 'лига')
        self.assertEqual(template.payload['sbc']['data']['maxRatingForSolver'], 82)
        self.assertEqual(template.payload['sbc']['data']['crystalOverflow'], 50)
        self.assertTrue(SbcSetItem.objects.get(sbc_set=first, template=template).priority)
        self.assertFalse(SbcSetItem.objects.get(sbc_set=second, template=template).priority)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.version, 2)
        self.assertEqual(second.version, 2)
        started = self._api('session/start', {
            'email': 'a@b.com',
            'client': {'engine': 'core-v2', 'version': '1', 'known_modes': []},
        })
        session = started.json()['data']['session']
        listed = self._api('sbc/list', {'session': session})
        item = listed.json()['data']['items'][0]
        self.assertTrue(item['priority'])
        self.assertEqual(item['payload']['sbc']['data']['filters'][0]['rating']['min'], 81)

    def test_бот_присылает_приоритет_и_настройки(self):
        payload = {
            'sbc': {
                'name': 'Gold',
                'data': {
                    'filters': [{
                        'name': 'ST',
                        'ruName': 'Нап',
                        'rating': {'min': 75, 'max': 83},
                        'futBinPercent': 90,
                    }],
                    'onlyPlayerFromClub': False,
                },
            },
        }
        template = SbcTemplate.objects.create(name='Gold', payload=payload, version=1)
        evening = SbcSet.objects.create(name='Вечер', version=1)
        morning = SbcSet.objects.create(name='Утро', version=1)
        SbcSetItem.objects.create(sbc_set=evening, template=template, priority=False, position=0)
        SbcSetItem.objects.create(sbc_set=morning, template=template, priority=True, position=0)
        sent = {
            'sbc': {
                'name': 'Gold',
                'data': {
                    'filters': [{
                        'name': 'ST',
                        'ruName': 'Нап',
                        'rating': {'min': 88, 'max': 90},
                        'futBinPercent': 80,
                    }],
                    'onlyPlayerFromClub': True,
                    'solveIfMoreThan100Duplicates': True,
                    'priority': True,
                },
            },
        }
        response = self._api('sbc/save', {'items': [{'name': 'Gold', 'payload': sent}]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['data']['conflicts'], [])
        template.refresh_from_db()
        data = template.payload['sbc']['data']
        self.assertEqual(data['filters'][0]['rating']['min'], 88)
        self.assertTrue(data['onlyPlayerFromClub'])
        self.assertTrue(SbcSetItem.objects.get(sbc_set=evening, template=template).priority)
        self.assertTrue(SbcSetItem.objects.get(sbc_set=morning, template=template).priority)
        page = self.client.get('/farm/filters/?set=%s&tile=%s' % (evening.id, template.id))
        self.assertContains(page, 'value="88"')
        self.assertContains(page, 'name="onlyPlayerFromClub" value="1" checked')
        self.assertContains(page, 'name="solveIfMoreThan100Duplicates" value="1" checked')
        body = page.content.decode('utf-8')
        priority = body.split('<h3>Приоритет</h3>', 1)[1].split('<h3>Не приоритет</h3>', 1)[0]
        self.assertIn('Gold', priority)
        cleared = dict(sent)
        cleared['sbc'] = dict(sent['sbc'])
        cleared['sbc']['data'] = dict(sent['sbc']['data'])
        cleared['sbc']['data']['priority'] = False
        cleared['sbc']['data']['onlyPlayerFromClub'] = False
        again = self._api('sbc/save', {'items': [{'name': 'Gold', 'payload': cleared}]})
        self.assertEqual(again.json()['data']['conflicts'], [])
        self.assertFalse(SbcSetItem.objects.get(sbc_set=evening, template=template).priority)
        self.assertFalse(SbcSetItem.objects.get(sbc_set=morning, template=template).priority)
        untouched = self._api('sbc/save', {'items': [{'name': 'Gold', 'payload': payload}]})
        self.assertEqual(untouched.json()['data']['conflicts'], [])
        self.assertFalse(SbcSetItem.objects.get(sbc_set=evening, template=template).priority)

    def test_шаблон_без_набора_виден_и_правится(self):
        payload = {
            'sbc': {
                'name': 'Gold',
                'data': {
                    'filters': [{
                        'name': 'ST',
                        'ruName': 'Нап',
                        'rating': {'min': 75, 'max': 83},
                        'futBinPercent': 90,
                    }],
                },
            },
        }
        template = SbcTemplate.objects.create(name='Gold', payload=payload, version=1)
        page = self.client.get('/farm/filters/')
        self.assertContains(page, 'Gold')
        self.assertContains(page, 'ни в одном наборе')
        response = self.client.post('/farm/filters/', {
            'action': 'save_template',
            'template_id': str(template.id),
            'slot_count': '1',
            'min-0': '81',
            'max-0': '84',
            'percent-0': '90',
            'maxRatingForSolver': '82',
            'crystalOverflow': '50',
        })
        self.assertContains(response, 'Шаблон «Gold» сохранён')
        self.assertContains(response, 'value="81"')
        template.refresh_from_db()
        self.assertEqual(template.version, 2)
        self.assertEqual(template.payload['sbc']['data']['filters'][0]['rating']['min'], 81)
        self.assertEqual(template.payload['sbc']['data']['maxRatingForSolver'], 82)
        self.assertEqual(template.payload['sbc']['data']['crystalOverflow'], 50)

    def test_шаблон_собирается_в_набор_папки(self):
        template = SbcTemplate.objects.create(name='Gold', payload={'sbc': {'data': {}}}, version=1)
        folder = Folder.objects.create(name='Вечер', filter=default_filter())
        created = self.client.post('/farm/filters/', {'action': 'create_set', 'name': 'Вечер'})
        self.assertContains(created, 'Набор «Вечер» создан')
        sbc_set = SbcSet.objects.get(name='Вечер')
        added = self.client.post('/farm/filters/', {
            'action': 'add_to_set',
            'set_id': str(sbc_set.id),
            'template_id': str(template.id),
            'priority': '1',
        })
        self.assertContains(added, 'Шаблон «Gold» добавлен в набор «Вечер»')
        body = added.content.decode('utf-8')
        priority = body.split('<h3>Приоритет</h3>', 1)[1].split('<h3>Не приоритет</h3>', 1)[0]
        self.assertIn('Gold', priority)
        link = SbcSetItem.objects.get(sbc_set=sbc_set, template=template)
        self.assertTrue(link.priority)
        self.client.post('/farm/filters/', {
            'action': 'attach_set',
            'sbc_set_id': str(sbc_set.id),
            'folder_id': str(folder.id),
        })
        folder.refresh_from_db()
        self.assertEqual(folder.sbc_set_id, sbc_set.id)
        removed = self.client.post('/farm/filters/', {
            'action': 'remove_from_set',
            'set_id': str(sbc_set.id),
            'template_id': str(template.id),
        })
        self.assertContains(removed, 'Шаблон «Gold» убран из набора «Вечер»')
        self.assertFalse(SbcSetItem.objects.filter(sbc_set=sbc_set, template=template).exists())
        empty = self.client.post('/farm/filters/', {'action': 'create_set', 'name': '  '})
        self.assertContains(empty, 'Нужно имя набора')
        again = self.client.post('/farm/filters/', {'action': 'create_set', 'name': 'Вечер'})
        self.assertContains(again, 'Набор «Вечер» уже есть')

    def test_набор_переименовывается_и_удаляется(self):
        sbc_set = SbcSet.objects.create(name='Вечер')
        SbcSet.objects.create(name='Утро')
        folder = Folder.objects.create(name='Ночь', filter=default_filter(), sbc_set=sbc_set)
        renamed = self.client.post('/farm/filters/', {
            'action': 'rename_set',
            'set_id': str(sbc_set.id),
            'name': 'Поздний',
        })
        self.assertContains(renamed, 'Набор переименован в «Поздний»')
        sbc_set.refresh_from_db()
        self.assertEqual(sbc_set.name, 'Поздний')
        duplicate = self.client.post('/farm/filters/', {
            'action': 'rename_set',
            'set_id': str(sbc_set.id),
            'name': 'Утро',
        })
        self.assertContains(duplicate, 'Набор «Утро» уже есть')
        empty = self.client.post('/farm/filters/', {
            'action': 'rename_set',
            'set_id': str(sbc_set.id),
            'name': '  ',
        })
        self.assertContains(empty, 'Нужно имя набора')
        removed = self.client.post('/farm/filters/', {
            'action': 'delete_set',
            'set_id': str(sbc_set.id),
        })
        self.assertContains(removed, 'Набор «Поздний» удалён')
        self.assertFalse(SbcSet.objects.filter(id=sbc_set.id).exists())
        folder.refresh_from_db()
        self.assertIsNone(folder.sbc_set_id)

    def test_выбранные_шаблоны_попадают_в_набор(self):
        gold = SbcTemplate.objects.create(name='Gold', payload={'sbc': {'data': {}}}, version=1)
        silver = SbcTemplate.objects.create(name='Silver', payload={'sbc': {'data': {}}}, version=1)
        sbc_set = SbcSet.objects.create(name='Вечер')
        page = self.client.get('/farm/filters/')
        self.assertContains(page, 'name="template_id"')
        add_form = page.content.decode('utf-8').split('value="add_selected"', 1)[0].rsplit('<form', 1)[-1]
        self.assertNotIn('name="priority"', add_form)
        opened = self.client.get('/farm/filters/?set=%s' % sbc_set.id)
        add_one = opened.content.decode('utf-8').split('value="add_to_set"', 1)[0].rsplit('<form', 1)[-1]
        self.assertNotIn('name="priority"', add_one)
        added = self.client.post('/farm/filters/', {
            'action': 'add_selected',
            'set_id': str(sbc_set.id),
            'template_id': [str(gold.id), str(silver.id)],
            'priority': '1',
        })
        self.assertContains(added, 'В набор «Вечер» добавлено 2')
        self.assertTrue(SbcSetItem.objects.get(sbc_set=sbc_set, template=gold).priority)
        self.assertTrue(SbcSetItem.objects.get(sbc_set=sbc_set, template=silver).priority)
        self.assertContains(added, '<h3>Приоритет</h3>')
        self.assertContains(added, '<h3>Не приоритет</h3>')
        empty = self.client.post('/farm/filters/', {'action': 'add_selected', 'set_id': str(sbc_set.id)})
        self.assertContains(empty, 'Ничего не выбрано')

    def test_приоритет_стоит_после_100_дублей(self):
        template = SbcTemplate.objects.create(name='Gold', payload={'sbc': {'data': {}}}, version=1)
        sbc_set = SbcSet.objects.create(name='Вечер')
        SbcSetItem.objects.create(sbc_set=sbc_set, template=template, priority=False, position=0)
        response = self.client.get('/farm/filters/?set=%s&tile=%s' % (sbc_set.id, template.id))
        form = response.content.decode('utf-8').split('value="save_sbc"', 1)[1]
        self.assertLess(form.find('если 100 дублей'), form.find('name="priority"'))
        self.assertLess(form.find('name="priority"'), form.find('особые карты'))
        opened = self.client.get('/farm/filters/?template=%s' % template.id)
        template_form = opened.content.decode('utf-8').split('value="save_template"', 1)[1]
        self.assertLess(template_form.find('если 100 дублей'), template_form.find('name="priority"'))
        self.assertLess(template_form.find('name="priority"'), template_form.find('особые карты'))
        saved = self.client.post('/farm/filters/', {
            'action': 'save_template',
            'template_id': str(template.id),
            'slot_count': '0',
            'priority': '1',
        })
        self.assertContains(saved, 'Приоритет записан во все наборы')
        self.assertTrue(SbcSetItem.objects.get(sbc_set=sbc_set, template=template).priority)
        groups = self.client.get('/farm/filters/?set=%s' % sbc_set.id)
        body = groups.content.decode('utf-8')
        self.assertIn('sbc-split', body)
        priority = body.split('<h3>Приоритет</h3>', 1)[1].split('<h3>Не приоритет</h3>', 1)[0]
        regular = body.split('<h3>Не приоритет</h3>', 1)[1]
        self.assertIn('Gold', priority)
        self.assertIn('Нет', regular.split('<h3>', 1)[0])

    def test_аккаунт_показывает_набор_папки(self):
        account = Account.objects.get(email='a@b.com')
        sbc_set = SbcSet.objects.create(name='Ночной')
        folder = Folder.objects.create(name='Ночь', filter=default_filter(), sbc_set=sbc_set)
        replace_members(folder, [account])
        card = self.client.get('/farm/accounts/%s/' % account.id)
        self.assertContains(card, 'Ночной')
        self.assertContains(card, 'Ночь')
        self.assertContains(card, 'Набор папки')
        listing = self.client.get('/farm/accounts/')
        self.assertContains(listing, 'Ночной')
        self.assertContains(listing, 'Ночь')

    def _folder_with_accounts(self, name='Ночь'):
        first = Account.objects.get(email='a@b.com')
        second = Account.objects.create(email='second@b.com')
        folder = Folder.objects.create(name=name, filter=default_filter())
        replace_members(folder, [first, second])
        return folder, first, second

    def _active_set_ids(self, *accounts):
        return [
            SbcAssignment.objects.get(account=account, state=SbcAssignment.STATE_ACTIVE).sbc_set_id
            for account in accounts
        ]

    def test_сбч_папки_уходят_всем_аккаунтам(self):
        gold = SbcTemplate.objects.create(name='Gold', payload={'a': 1})
        silver = SbcTemplate.objects.create(name='Silver', payload={'b': 2})
        SbcTemplate.objects.create(name='Bronze')
        folder, first, second = self._folder_with_accounts()
        outsider = Account.objects.create(email='out@b.com')
        url = '/farm/folders/%s/' % folder.id
        sent = self.client.post(url, {
            'action': 'send_sbc',
            'sbc_choice': ['%s:1' % gold.id, '%s:0' % silver.id, ''],
        })
        self.assertContains(sent, 'СБЧ отправлены на все аккаунты папки: 2')
        self.assertContains(sent, 'сейчас на аккаунтах: 2 из 2')
        self.assertContains(sent, 'value="%s:1" selected' % gold.id)
        self.assertContains(sent, 'value="%s:0" selected' % silver.id)
        folder.refresh_from_db()
        self.assertEqual(self._active_set_ids(first, second), [folder.sbc_set_id] * 2)
        self.assertFalse(SbcAssignment.objects.filter(account=outsider).exists())
        session = self._api('session/start', {'email': 'second@b.com'}).json()['data']['session']
        items = self._api('sbc/list', {'session': session}).json()['data']['items']
        self.assertEqual(
            [(item['name'], item['priority']) for item in items],
            [('Gold', True), ('Silver', False)],
        )

    def test_повторная_отправка_возвращает_сбч_собравшим(self):
        gold = SbcTemplate.objects.create(name='Gold')
        folder, first, second = self._folder_with_accounts()
        url = '/farm/folders/%s/' % folder.id
        body = {'action': 'send_sbc', 'sbc_choice': ['%s:1' % gold.id]}
        self.client.post(url, body)
        session = self._api('session/start', {'email': 'a@b.com'}).json()['data']['session']
        old_id = self._api('sbc/list', {'session': session}).json()['data']['assignment']['id']
        self._api('sbc/finish', {'session': session, 'assignment_id': old_id})
        page = self.client.get(url)
        self.assertContains(page, 'сейчас на аккаунтах: 1 из 2')
        again = self.client.post(url, body)
        self.assertContains(again, 'сейчас на аккаунтах: 2 из 2')
        self._api('sbc/finish', {'session': session, 'assignment_id': old_id})
        folder.refresh_from_db()
        self.assertEqual(self._active_set_ids(first, second), [folder.sbc_set_id] * 2)

    def test_правка_сбч_папки_не_меняет_общий_набор(self):
        gold = SbcTemplate.objects.create(name='Gold')
        silver = SbcTemplate.objects.create(name='Silver')
        shared = SbcSet.objects.create(name='Вечер')
        SbcSetItem.objects.create(sbc_set=shared, template=gold, priority=True)
        folder, _first, _second = self._folder_with_accounts()
        folder.sbc_set = shared
        folder.save(update_fields=['sbc_set'])
        other = Folder.objects.create(name='Утро', filter=default_filter(), sbc_set=shared)
        url = '/farm/folders/%s/' % folder.id
        self.client.post(url, {'action': 'save_sbc', 'sbc_choice': ['%s:1' % gold.id]})
        folder.refresh_from_db()
        self.assertEqual(folder.sbc_set_id, shared.id)
        self.client.post(url, {'action': 'save_sbc', 'sbc_choice': ['%s:1' % silver.id]})
        folder.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(folder.sbc_set.own_folder_id, folder.id)
        self.assertEqual(other.sbc_set_id, shared.id)
        self.assertEqual([item.template_id for item in shared.items.all()], [gold.id])
        self.assertEqual([item.template_id for item in folder.sbc_set.items.all()], [silver.id])
        self.assertFalse(SbcAssignment.objects.exists())
        refused = self.client.post('/farm/filters/', {
            'action': 'attach_set',
            'sbc_set_id': str(folder.sbc_set_id),
            'folder_id': str(other.id),
        })
        self.assertContains(refused, 'привязать его нельзя')
        other.refresh_from_db()
        self.assertEqual(other.sbc_set_id, shared.id)

    def test_пустой_список_снимает_сбч_с_папки(self):
        gold = SbcTemplate.objects.create(name='Gold')
        folder, _first, _second = self._folder_with_accounts()
        url = '/farm/folders/%s/' % folder.id
        self.client.post(url, {'action': 'send_sbc', 'sbc_choice': ['%s:1' % gold.id]})
        refused = self.client.post(url, {'action': 'send_sbc', 'sbc_choice': ['', 'x:1', '999999:1']})
        self.assertContains(refused, 'Выберите хотя бы одну СБЧ')
        self.assertContains(refused, 'сейчас на аккаунтах: 2 из 2')
        cleared = self.client.post(url, {'action': 'save_sbc', 'sbc_choice': ['']})
        self.assertContains(cleared, 'СБЧ сняты с папки, аккаунтов: 2')
        folder.refresh_from_db()
        self.assertIsNone(folder.sbc_set_id)
        self.assertFalse(SbcAssignment.objects.filter(state=SbcAssignment.STATE_ACTIVE).exists())

    def _push(self, session, kind, data, at=None, event_id='evt-1'):
        response = self._api('events/push', {
            'session': session,
            'events': [{
                'id': event_id,
                'type': kind,
                'at': (at or timezone.now()).isoformat(),
                'data': data,
            }],
        })
        return response.json()['data']

    def _bot_list(self, *names, rating=80, priority=True):
        items = [
            {'sbc': {'name': name, 'data': {'priority': priority, 'filters': [{'rating': rating}]}}}
            for name in names
        ]
        return {'priority': priority, 'items': items}

    def _bot_session(self, email='a@b.com'):
        return self._api('session/start', {'email': email}).json()['data']['session']

    def test_список_с_бота_уходит_всей_папке(self):
        folder, first, second = self._folder_with_accounts('SBC ночь')
        silver = SbcTemplate.objects.create(name='Silver')
        old = SbcTemplate.objects.create(name='Old')
        own = SbcSet.objects.create(name='Папка: SBC ночь', own_folder=folder)
        SbcSetItem.objects.create(sbc_set=own, template=silver, priority=False)
        SbcSetItem.objects.create(sbc_set=own, template=old, priority=True)
        folder.sbc_set = own
        folder.save(update_fields=['sbc_set'])
        extra = Folder.objects.create(name='Другая', filter=default_filter())
        replace_members(extra, [first])
        sent_at = timezone.now()
        pushed = self._push(self._bot_session(), 'sbc.send_list', self._bot_list('Gold', 'Icon'), sent_at)
        self.assertEqual(pushed['accepted'], ['evt-1'])
        folder.refresh_from_db()
        extra.refresh_from_db()
        self.assertIsNone(extra.sbc_set_id)
        self.assertEqual(self._active_set_ids(first, second), [folder.sbc_set_id] * 2)
        links = {item.template.name: item.priority for item in folder.sbc_set.items.all()}
        self.assertEqual(links, {'Silver': False, 'Gold': True, 'Icon': True})
        self.assertEqual(SbcAssignment.objects.get(account=second).assigned_at, sent_at)

    def test_повтор_события_и_старый_список_не_затирают_новый(self):
        folder, first, _second = self._folder_with_accounts()
        session = self._bot_session()
        sent_at = timezone.now()
        self._push(session, 'sbc.send_list', self._bot_list('Gold', rating=80), sent_at)
        self._push(session, 'sbc.list_done', {'names': ['Gold']}, event_id='evt-2')
        self._push(session, 'sbc.send_list', self._bot_list('Gold', rating=80), sent_at)
        late = self._push(
            session, 'sbc.send_list', self._bot_list('Late'), sent_at - timedelta(hours=1), 'evt-3',
        )
        self.assertEqual(late['rejected'], [])
        self.assertFalse(
            SbcAssignment.objects.filter(account=first, state=SbcAssignment.STATE_ACTIVE).exists()
        )
        self.assertFalse(SbcTemplate.objects.filter(name='Late').exists())
        self._push(session, 'sbc.send_list', self._bot_list('Gold', rating=85), event_id='evt-4')
        folder.refresh_from_db()
        self.assertEqual(self._active_set_ids(first), [folder.sbc_set_id])
        gold = SbcTemplate.objects.get(name='Gold')
        self.assertEqual(gold.payload['sbc']['data']['filters'][0]['rating'], 85)
        self.assertEqual(gold.version, 2)

    def test_список_закрывается_только_когда_сдан_целиком(self):
        _folder, first, second = self._folder_with_accounts()
        session = self._bot_session()
        self._push(session, 'sbc.send_list', self._bot_list('Gold', 'Icon'))
        self._push(session, 'sbc.list_done', {'names': ['Gold']}, event_id='evt-2')
        self.assertEqual(len(self._active_set_ids(first, second)), 2)
        self._push(session, 'sbc.list_done', {'names': ['Gold', 'Icon', 'Old']}, event_id='evt-3')
        closed = SbcAssignment.objects.get(account=first)
        self.assertEqual(closed.state, SbcAssignment.STATE_FINISHED)
        self.assertEqual({item['name'] for item in closed.finished_items}, {'Gold', 'Icon'})
        self.assertEqual(len(self._active_set_ids(second)), 1)

    def test_неприоритетный_список_с_бота_становится_общим(self):
        self._folder_with_accounts()
        session = self._bot_session()
        self._push(session, 'sbc.send_list', self._bot_list('Gold', 'Silver', priority=False))
        self._push(session, 'sbc.send_list', self._bot_list('Silver', priority=False), event_id='evt-2')
        self.assertFalse(SbcAssignment.objects.exists())
        items = self._api('sbc/list', {'session': session}).json()['data']['items']
        self.assertEqual([(item['name'], item['priority']) for item in items], [('Silver', False)])

    def test_список_без_папки_или_без_имён_отклоняется(self):
        session = self._bot_session()
        refused = self._push(session, 'sbc.send_list', self._bot_list('Gold'))
        self.assertEqual(refused['rejected'], [{'id': 'evt-1', 'code': 'sbc_list_refused'}])
        self._folder_with_accounts()
        empty = self._push(session, 'sbc.send_list', {'priority': True, 'items': [{}, 'x']})
        self.assertEqual(empty['rejected'][0]['code'], 'sbc_list_refused')
        self.assertFalse(SbcAssignment.objects.exists())

    def test_удаление_папки_оставляет_сбч_на_аккаунтах(self):
        gold = SbcTemplate.objects.create(name='Gold')
        folder, first, second = self._folder_with_accounts()
        url = '/farm/folders/%s/' % folder.id
        self.client.post(url, {'action': 'send_sbc', 'sbc_choice': ['%s:1' % gold.id]})
        self.client.post(url, {'action': 'delete'})
        self.assertEqual(len(self._active_set_ids(first, second)), 2)
        repeat = Folder.objects.create(name='Ночь', filter=default_filter())
        self.client.post('/farm/folders/%s/' % repeat.id, {
            'action': 'save_sbc',
            'sbc_choice': ['%s:1' % gold.id],
        })
        repeat.refresh_from_db()
        self.assertEqual(repeat.sbc_set.name, 'Папка: Ночь (2)')

    def test_сессия_без_аккаунта_не_закрывает_чужие_сбч(self):
        gold = SbcTemplate.objects.create(name='Gold')
        folder, first, second = self._folder_with_accounts()
        self.client.post('/farm/folders/%s/' % folder.id, {
            'action': 'send_sbc',
            'sbc_choice': ['%s:1' % gold.id],
        })
        session = self._api('session/start', {'email': 'ghost@b.com'}).json()['data']['session']
        response = self._api('sbc/finish', {'session': session})
        self.assertTrue(response.json()['ok'])
        self.assertEqual(len(self._active_set_ids(first, second)), 2)

    def test_карточка_аккаунта_без_ссылки_на_трафик(self):
        account = Account.objects.get(email='a@b.com')
        other = Account.objects.create(email='other@b.com')
        quiet = Account.objects.create(email='quiet@b.com')
        today = timezone.localdate()
        TrafficUse.objects.create(
            account=account,
            client_event_id='card-1',
            date=today,
            at=timezone.now(),
            action='Ввод email',
            bytes=1048576,
            ip='91.210.14.20',
        )
        TrafficUse.objects.create(
            account=account,
            client_event_id='card-old',
            date=today - timedelta(days=1),
            at=timezone.now(),
            action='Чужие сутки',
            bytes=1048576,
        )
        TrafficUse.objects.create(
            account=other,
            client_event_id='card-other',
            date=today,
            at=timezone.now(),
            action='Чужой аккаунт',
            bytes=1048576,
        )
        card = self.client.get('/farm/accounts/%s/' % account.id)
        self.assertNotContains(card, '/farm/accounts/%s/traffic/' % account.id)
        self.assertNotContains(card, 'Посмотреть трафик за сутки')
        page = self.client.get('/farm/accounts/%s/traffic/' % account.id)
        self.assertContains(page, 'a@b.com')
        self.assertContains(page, 'Ввод email')
        self.assertContains(page, '91.210.14.20')
        self.assertContains(page, '1,00')
        self.assertNotContains(page, 'Чужие сутки')
        self.assertNotContains(page, 'Чужой аккаунт')
        foreign = self.client.get('/farm/accounts/%s/traffic/' % other.id)
        self.assertContains(foreign, 'Чужой аккаунт')
        self.assertNotContains(foreign, 'Ввод email')
        empty = self.client.get('/farm/accounts/%s/traffic/' % quiet.id)
        self.assertContains(empty, 'нет записей')

    def test_сутки_показывают_карты_рядом_с_трафиком(self):
        account = Account.objects.get(email='a@b.com')
        today = timezone.localdate()
        AccountDailySummary.objects.create(
            account=account,
            date=today,
            total_traffic_bytes=4000000,
            traffic_preview=1500000,
            card_count=1,
            preview_opened=1,
            club_cards=0,
        )
        DailyAction.objects.create(
            account=account,
            client_event_id='ui-preview',
            date=today,
            at=timezone.now(),
            kind='preview_pack',
            status='opened',
            traffic_bytes=1500000,
            card_count=1,
            payload={'cards': [{'name': 'G. Xhaka', 'rating': 86, 'price': 1800}], 'summary_price': 3200, 'pack_price': 7500},
        )
        DailyAction.objects.create(
            account=account,
            client_event_id='ui-club',
            date=today,
            at=timezone.now(),
            kind='club',
            status='снят',
            traffic_bytes=2000000,
            card_count=42,
            payload={
                'cards': [
                    {'name': 'K. De Bruyne', 'rating': 91, 'price': 185000},
                    {'name': 'Pedri', 'rating': 86, 'price': 38000},
                ],
                'untradeable_count': 40,
            },
        )
        DailyAction.objects.create(
            account=account,
            client_event_id='ui-packs-untrade',
            date=today,
            at=timezone.now(),
            kind='packs',
            status='открыты',
            traffic_bytes=500000,
            card_count=6,
            payload={'cards': [], 'untradeable_count': 6},
        )
        page = self.client.get('/farm/day/')
        self.assertContains(page, 'a@b.com')
        self.assertContains(page, 'G. Xhaka')
        self.assertContains(page, '<summary>1 прод.</summary>', html=False)
        self.assertContains(page, '<summary>2 прод. · 40 непрод.</summary>', html=False)
        self.assertContains(page, '6 непрод.')
        self.assertContains(page, 'Пак предпросмотра')
        self.assertContains(page, '1.43 МБ')
        card = self.client.get('/farm/accounts/%s/' % account.id)
        self.assertContains(card, 'G. Xhaka')
        self.assertContains(card, 'Сегодня')

    def test_фильтры_заменяют_рынок(self):
        response = self.client.post('/farm/filters/', {
            'action': 'replace_market',
            'market_json': '[{"title": "gold", "payload": {"min": 1}}]',
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Список рынка заменён')
        self.assertTrue(MarketFilter.objects.filter(title='gold').exists())

    def _attempt(self, account, name, outcome, reason='', at=None, priority=False):
        return SbcAttempt.objects.create(
            account=account,
            client_event_id='t-%s' % SbcAttempt.objects.count(),
            sbc_name=name,
            outcome=outcome,
            reason=reason,
            priority=priority,
            occurred_at=at or timezone.now(),
        )

    def _send_two_sbc(self):
        gold = SbcTemplate.objects.create(name='Gold')
        silver = SbcTemplate.objects.create(name='Silver')
        folder, first, second = self._folder_with_accounts()
        self.client.post('/farm/folders/%s/' % folder.id, {
            'action': 'send_sbc',
            'sbc_choice': ['%s:1' % gold.id, '%s:0' % silver.id],
        })
        return folder, first, second

    def _emails(self, query):
        rows = self.client.get('/farm/sbc/?%s' % query).context['rows']
        return [row['account'].email for row in rows]

    def test_сбор_сбч_показывает_кто_не_собрал_и_почему(self):
        folder, first, second = self._send_two_sbc()
        self._attempt(first, 'Gold', 'failed', 'солвер не дал решения')
        self._attempt(first, 'Gold', 'collected')
        self._attempt(first, 'Silver', 'failed', 'Очки: 60 из 75')
        self._attempt(second, 'Gold', 'missing', 'не нашёл на хабе')
        page = self.client.get('/farm/sbc/')
        self.assertContains(page, 'Очки: 60 из 75')
        self.assertContains(page, 'Не хватает очков')
        summary = {row['name']: row for row in page.context['summary']}
        self.assertEqual(summary['Gold']['collected'], 1)
        self.assertEqual(summary['Gold']['missing'], 1)
        self.assertEqual(summary['Gold']['failed'], 0)
        self.assertEqual(summary['Silver']['waiting'], 1)
        self.assertEqual([row['account'].email for row in page.context['rows']], ['second@b.com', 'a@b.com'])
        self.assertContains(page, 'Silver: Заходил, но не дошёл')
        self.assertEqual(self._emails('mode=none'), ['second@b.com'])
        self.assertEqual(self._emails('sbc=Gold'), ['second@b.com'])
        self.assertEqual(self._emails('sbc=Gold&mode=all&state=collected'), ['a@b.com'])
        self.assertEqual(self._emails('sbc=Gold&sbc=Silver&sort=email'), ['a@b.com', 'second@b.com'])
        self.assertEqual(self._emails('priority=1'), ['second@b.com'])
        self.assertEqual(self._emails('reason=score'), ['a@b.com'])
        self.assertEqual(self._emails('state=collected&reason=score&mode=all'), [])
        self.assertEqual(self._emails('set=%s&mode=none' % folder.sbc_set_id), ['second@b.com'])

    def test_сбор_сбч_после_повторной_отправки_начинается_заново(self):
        _folder, first, second = self._send_two_sbc()
        self._attempt(first, 'Gold', 'collected')
        page = self.client.post('/farm/sbc/?sort=email', {
            'action': 'resend',
            'account_id': [str(first.id)],
        }, follow=True)
        self.assertContains(page, 'СБЧ отправлены повторно: 1')
        self.assertContains(page, 'раньше собрал')
        self.assertEqual(self._emails('sbc=Gold&mode=none&sort=email'), ['a@b.com', 'second@b.com'])
        self.assertEqual(self._emails('sbc=Gold&mode=all&state=collected&period=week'), ['a@b.com'])

    def test_сбор_сбч_собирает_папку_и_открывает(self):
        _folder, first, _second = self._send_two_sbc()
        url = '/farm/sbc/?sbc=Gold'
        for expected in ('Не собрали', 'Не собрали (2)'):
            response = self.client.post(url, {
                'action': 'folder',
                'name': 'Не собрали',
                'account_id': [str(first.id)],
            })
            self.assertRedirects(response, url)
            folder = Folder.objects.get(name=expected)
            self.assertEqual([item.account_id for item in folder.members.all()], [first.id])
        self.client.post(url, {'action': 'open', 'account_id': [str(first.id)]})
        self.assertEqual(AgentCommand.objects.get(action='open').email, 'a@b.com')
        empty = self.client.post(url, {'action': 'open'}, follow=True)
        self.assertContains(empty, 'Ничего не выбрано')

    def test_закрытый_список_помнит_сбч_а_снятый_нет(self):
        _folder, first, second = self._send_two_sbc()
        session = self._api('session/start', {'email': 'a@b.com', 'ea_account_id': 1}).json()['data']['session']
        self._api('sbc/finish', {'session': session})
        SbcSetItem.objects.all().delete()
        page = self.client.get('/farm/sbc/?mode=all')
        self.assertEqual([row['account'].email for row in page.context['rows']], ['a@b.com'])
        self.assertContains(page, 'Заходил, но не дошёл')
        self.client.post('/farm/accounts/%s/' % first.id, {'action': 'unassign'})
        clear_assignment(second)
        self.assertEqual(resend_sets([second.id]), 0)

    def test_матрица_папки_и_история_аккаунта(self):
        folder, first, _second = self._send_two_sbc()
        self._attempt(first, 'Gold', 'failed', 'таймаут сдачи')
        page = self.client.get('/farm/folders/%s/' % folder.id)
        self.assertContains(page, 'title="таймаут сдачи"')
        self.assertContains(page, '/farm/sbc/?folder=%s' % folder.id)
        card = self.client.get('/farm/accounts/%s/' % first.id)
        self.assertContains(card, 'История попыток СБЧ')
        self.assertContains(card, 'таймаут сдачи')

    def test_событие_сбч_принимает_новые_итоги(self):
        session = self._api('session/start', {'email': 'a@b.com', 'ea_account_id': 1}).json()['data']['session']
        events = [
            {'id': 'e-%s' % outcome, 'type': 'sbc.attempt', 'data': {'name': 'Gold', 'outcome': outcome, 'reason': 'х' * 300}}
            for outcome in ('missing', 'skipped', 'странный')
        ]
        events.append({'id': 'e-empty', 'type': 'sbc.attempt', 'data': {'outcome': 'failed'}})
        data = self._api('events/push', {'session': session, 'events': events}).json()['data']
        self.assertEqual(data['accepted'], ['e-missing', 'e-skipped', 'e-странный'])
        self.assertEqual(data['rejected'], [{'id': 'e-empty', 'code': 'bad_request'}])
        self.assertEqual(
            list(SbcAttempt.objects.order_by('id').values_list('outcome', flat=True)),
            ['missing', 'skipped', 'failed'],
        )

    def test_экран_ошибок_открывается(self):
        response = self.client.get('/farm/errors/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Ошибки за 7 дней')
        self.assertNotContains(response, 'http-equiv="refresh"')

    def test_все_экраны_пульта_открываются(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        account = Account.objects.get(email='a@b.com')
        pages = [
            '/farm/',
            '/farm/folders/%s/' % folder.id,
            '/farm/folders/%s/modes/' % folder.id,
            '/farm/schedule/',
            '/farm/pc/',
            '/farm/accounts/',
            '/farm/accounts/%s/' % account.id,
            '/farm/filters/',
            '/farm/sbc/',
            '/farm/errors/',
            '/farm/import/',
        ]
        for url in pages:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)

    def test_карточка_папки_без_автообновления_и_textarea(self):
        folder = Folder.objects.create(
            name='Свои',
            filter=default_filter(),
            modes=[{'key': 'collectSBC', 'value': None}],
            modes_text='Собрать СБЧ+',
        )
        response = self.client.get('/farm/folders/%s/' % folder.id)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'http-equiv="refresh"')
        self.assertNotContains(response, 'name="modes_text"')
        self.assertNotContains(response, 'name="play_mode"')
        self.assertNotContains(response, 'SBCmode')
        self.assertNotContains(response, 'Набор СБЧ')
        self.assertNotContains(response, 'Гасить Chrome')
        self.assertNotContains(response, 'Распространить СБЧ на аккаунты')
        self.assertNotContains(response, 'Кого открывать')
        self.assertContains(response, 'Редактировать моды')
        self.assertContains(response, 'Выбор аккаунтов')
        self.assertContains(response, 'Собрать СБЧ')
        self.assertContains(response, 'mode-pill')
        self.assertContains(response, '/farm/folders/%s/modes/' % folder.id)

    def test_сохранение_папки_не_затирает_моды(self):
        folder = Folder.objects.create(
            name='Свои',
            filter=default_filter(),
            modes=[{'key': 'collectSBC', 'value': None}],
            modes_text='Собрать СБЧ+',
        )
        response = self.client.post('/farm/folders/%s/' % folder.id, {
            'action': 'save',
            'name': 'Свои',
            'open_at_a_time': '1',
            'order': 'email',
        })
        self.assertEqual(response.status_code, 200)
        folder.refresh_from_db()
        self.assertEqual(folder.modes, [{'key': 'collectSBC', 'value': None}])

    def test_сохранение_папки_обновляет_активный_круг(self):
        folder = Folder.objects.create(
            name='Свои',
            filter=default_filter(),
            open_at_a_time=1,
            modes=[{'key': 'collectSBC', 'value': None}],
        )
        account = Account.objects.get(email='a@b.com')
        replace_members(folder, [account])
        start_folder(folder, worker=Worker.objects.get(worker_id='this-pc'))
        response = self.client.post('/farm/folders/%s/' % folder.id, {
            'action': 'save',
            'name': 'Свои',
            'open_at_a_time': '3',
            'order': 'email',
        })
        self.assertEqual(response.status_code, 200)
        run = folder.runs.get(state='active')
        self.assertEqual(run.open_at_a_time, 3)
        self.assertEqual(run.modes, [{'key': 'collectSBC', 'value': None}])

    def test_экран_модов_пишет_очередь(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter())
        page = self.client.get('/farm/folders/%s/modes/' % folder.id)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'http-equiv="refresh"')
        self.assertContains(page, 'Собрать СБЧ')
        self.assertContains(page, 'Собрать все сбч')
        self.assertNotContains(page, 'не выбран')
        self.assertContains(page, 'Открыть паки')
        self.assertContains(page, 'Проверить открылся ли рынок')
        self.assertContains(page, 'Собрать задания')
        self.assertContains(page, 'Разобрать нераспределенные')
        self.assertContains(page, 'class="mode-conditions-wrap"')
        self.assertContains(page, 'Ещё раз')
        self.assertContains(page, 'Перетащить')
        self.assertNotContains(page, '>Вверх<')
        self.assertNotContains(page, '>Вниз<')
        response = self.client.post('/farm/folders/%s/modes/' % folder.id, {
            'mode_collectSBC': '1',
            'mode_useBronze200ForSbc': '1',
            'mode_openPacks': '1',
            'mode_openTradablePacks': '1',
            'mode_openBronzePacksFromStore': '1',
            'mode_value_openBronzePacksFromStore': '1',
            'mode_startSnipe': '1',
            'mode_resetRequests': '1',
            'mode_value_resetRequests': '3',
            'mode_requests24hours': '1',
            'mode_value_requests24hours': '650',
            'mode_freeAccountSolving': '1',
            'mode_firstLoginToWeb': '1',
        })
        self.assertEqual(response.status_code, 302)
        folder.refresh_from_db()
        keys = [item['key'] for item in folder.modes]
        self.assertEqual(keys[0], 'firstLoginToWeb')
        self.assertEqual(keys[-1], 'freeAccountSolving')
        self.assertIn('collectAllSbc', keys)
        self.assertIn('openBronzePacksFromStore', keys)
        self.assertEqual(
            [item['value'] for item in folder.modes if item['key'] == 'resetRequests'][0],
            3,
        )
        self.assertIn('Собрать СБЧ+', folder.modes_text)

    def test_сохранение_модов_обновляет_активный_круг(self):
        folder = Folder.objects.create(name='Свои', filter=default_filter(), open_at_a_time=1)
        account = Account.objects.get(email='a@b.com')
        replace_members(folder, [account])
        start_folder(folder, worker=Worker.objects.get(worker_id='this-pc'))
        response = self.client.post('/farm/folders/%s/modes/' % folder.id, {
            'mode_collectSBC': '1',
        })
        self.assertEqual(response.status_code, 302)
        folder.refresh_from_db()
        run = folder.runs.get(state='active')
        self.assertEqual(run.modes, folder.modes)
        self.assertIn('collectSBC', [item['key'] for item in run.modes])

    def test_импорт_показывает_кому_не_хватает_данных_входа(self):
        Account.objects.all().delete()
        uploaded = SimpleUploadedFile(
            'accs.csv',
            b'email,totp,password\n'
            b'full@x.com,JBSW Y3DP EHPK 3PXP,secret-pass\n'
            b'nopass@x.com,JBSWY3DPEHPK3PXP,\n'
            b'badtotp@x.com,not-base32!,secret-pass\n',
            content_type='text/csv',
        )
        self.client.post('/farm/import/', {'csv_file': uploaded})
        Account.objects.create(email='empty@x.com')
        Account.objects.create(email='banned@x.com', ban=True)
        page = self.client.get('/farm/import/')
        self.assertContains(page, 'nopass@x.com — нет пароля')
        self.assertContains(page, 'badtotp@x.com — TOTP не читается')
        self.assertContains(page, 'empty@x.com — нет пароля, нет TOTP')
        self.assertNotContains(page, 'full@x.com')
        self.assertNotContains(page, 'banned@x.com')
        self.assertNotContains(page, 'secret-pass')

    def test_импорт_csv_с_экрана(self):
        page = self.client.get('/farm/import/')
        self.assertContains(page, 'type="file"')
        self.assertNotContains(page, 'http-equiv="refresh"')
        empty = self.client.post('/farm/import/', {'import_kind': 'csv'})
        self.assertContains(empty, 'Выберите файл CSV')
        self.assertEqual(Account.objects.filter(email='ui@x.com').count(), 0)
        uploaded = SimpleUploadedFile(
            'accs.csv',
            b'email,totp\nui@x.com,JBSWY3DPEHPK3PXP\n',
            content_type='text/csv',
        )
        response = self.client.post('/farm/import/', {'csv_file': uploaded})
        self.assertEqual(response.status_code, 200)
        account = Account.objects.get(email='ui@x.com')
        self.assertIsNone(account.ea_account_id)
        self.assertEqual(account.login_secret.totp_seed, 'JBSWY3DPEHPK3PXP')
        self.assertContains(response, 'Импорт завершён')
        self.assertContains(response, 'accs.csv')
