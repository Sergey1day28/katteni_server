import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pyotp
from django.test import TestCase
from django.utils import timezone

from farm_core.folder_filter import default_filter, replace_members
from farm_core.models import (
    Account,
    AccountDailySummary,
    AccountLoginSecret,
    AccountProxy,
    BotSession,
    DailyAction,
    DailyMetric,
    Folder,
    NotifyOutbox,
    RunEntry,
    SbcAttempt,
    TrafficUse,
    Worker,
)
from farm_core.circle import start_folder
from farm_core.tokens import hash_token


CONTRACT = Path(__file__).resolve().parent.parent / 'contract' / 'v1'


class ApiV1Tests(TestCase):
    def setUp(self):
        self.worker = Worker.objects.create(
            worker_id='pc-1',
            token_hash=hash_token('secret'),
            enabled=True,
        )
        self.account = Account.objects.create(
            ea_account_id=10011,
            email='a@b.com',
            name='Player',
        )
        self.folder = Folder.objects.create(
            name='Свои',
            filter=default_filter(),
            open_at_a_time=1,
            modes=[{'key': 'collectSBC', 'value': None}],
            play_mode='SBCmode',
        )
        replace_members(self.folder, [self.account])

    def _post(self, route, payload):
        return self.client.post(
            '/api/v1/%s' % route,
            data=json.dumps(payload),
            content_type='application/json',
        )

    def test_конверт_отказа_http_200(self):
        expected = json.loads((CONTRACT / 'session-start.unknown-session.json').read_text(encoding='utf-8'))
        response = self._post('session/heartbeat', expected['request'])
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body['ok'])
        self.assertEqual(body['error']['code'], expected['response']['error']['code'])

    def test_session_start_и_метрика(self):
        start_folder(self.folder, worker=self.worker)
        RunEntry.objects.filter(email='a@b.com').update(state=RunEntry.STATE_QUEUED)
        response = self._post('session/start', {
            'email': 'a@b.com',
            'ea_account_id': 10011,
            'client': {'engine': 'core-v2', 'version': '1', 'known_modes': ['collectSBC']},
            'snipe_settings_version': 0,
        })
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['data']['heartbeat_sec'], 60)
        self.assertEqual(body['data']['steps'][0]['key'], 'collectSBC')
        session = body['data']['session']
        pushed = self._post('events/push', {
            'session': session,
            'events': [{
                'id': 'evt-1',
                'type': 'metric.day',
                'at': '2026-10-31T12:00:00+03:00',
                'data': {'date': '2026-10-31', 'name': 'market_searches', 'value': 12},
            }],
        })
        self.assertTrue(pushed.json()['ok'])
        self.assertEqual(DailyMetric.objects.get().value, 12)
        finish = self._post('session/finish', {'session': session, 'reason': 'done', 'text': ''})
        self.assertTrue(finish.json()['ok'])
        self.assertEqual(finish.json()['data']['action'], 'close_browser')
        again = self._post('session/finish', {'session': session, 'reason': 'done'})
        self.assertEqual(again.json()['data']['action'], 'close_browser')

    def test_notify_кладёт_очередь(self):
        response = self._post('notify', {
            'email': 'a@b.com',
            'channel': 'important',
            'text': 'не удалось прогрузить',
            'dedup_key': 'page-a@b.com',
        })
        self.assertTrue(response.json()['ok'])
        self.assertTrue(NotifyOutbox.objects.filter(dedup_key='page-a@b.com').exists())

    def test_notify_auto_buy_уходит_в_телеграм(self):
        sent = []
        with patch('farm_core.bot_api.send_auto_buy', side_effect=lambda text: sent.append(text) or True):
            response = self._post('notify', {
                'email': 'a@b.com',
                'channel': 'auto_buy',
                'text': 'не удалось прогрузить',
                'dedup_key': 'page-a@b.com',
            })
        self.assertTrue(response.json()['ok'])
        self.assertEqual(sent, ['a@b.com не удалось прогрузить'])
        note = NotifyOutbox.objects.get(dedup_key='page-a@b.com')
        self.assertEqual(note.channel, 'auto_buy')
        self.assertEqual(note.state, NotifyOutbox.STATE_SENT)

    def test_notify_auto_buy_без_отправки_это_ошибка(self):
        with patch('farm_core.bot_api.send_auto_buy', return_value=False):
            response = self._post('notify', {
                'email': 'a@b.com',
                'channel': 'auto_buy',
                'text': 'тест Telegram',
                'dedup_key': 'tg-fail-a@b.com',
            })
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body['ok'])
        self.assertEqual(body['error']['code'], 'telegram_failed')
        self.assertIn('Telegram', body['error']['message'])

    def test_credentials_отдаёт_email(self):
        start_folder(self.folder, worker=self.worker)
        RunEntry.objects.filter(email='a@b.com').update(state=RunEntry.STATE_QUEUED)
        started = self._post('session/start', {
            'email': 'a@b.com',
            'client': {'engine': 'core-v2', 'version': '1', 'known_modes': []},
        })
        session = started.json()['data']['session']
        response = self._post('session/credentials', {'session': session})
        self.assertTrue(response.json()['ok'])
        self.assertEqual(response.json()['data']['email'], 'a@b.com')
        self.assertIn('code_ea', response.json()['data'])
        self.assertEqual(response.json()['data']['ea_password'], '')

    def test_proxy_по_email_без_сессии(self):
        AccountProxy.objects.create(account=self.account, host='1.2.3.4', port=8000, login='u', password='p')
        response = self._post('session/proxy', {'email': ' A@B.com '})
        body = response.json()
        self.assertTrue(body['ok'])
        self.assertTrue(body['data']['known'])
        self.assertEqual(body['data']['proxy'], {'host': '1.2.3.4', 'port': 8000, 'login': 'u', 'password': 'p'})
        self.assertFalse(body['data']['direct'])

    def test_proxy_не_задан_и_нет_email(self):
        empty = self._post('session/proxy', {'email': 'a@b.com'})
        self.assertTrue(empty.json()['ok'])
        self.assertIsNone(empty.json()['data']['proxy'])
        self.assertFalse(empty.json()['data']['direct'])
        self.account.direct_egress = True
        self.account.save(update_fields=['direct_egress'])
        AccountProxy.objects.create(account=self.account, host='9.9.9.9', port=1, login='a', password='b')
        direct = self._post('session/proxy', {'email': 'a@b.com'})
        self.assertTrue(direct.json()['data']['direct'])
        self.assertIsNone(direct.json()['data']['proxy'])
        self.account.direct_egress = False
        self.account.save(update_fields=['direct_egress'])
        unknown = self._post('session/proxy', {'email': 'nobody@x.com'})
        self.assertFalse(unknown.json()['data']['known'])
        self.assertIsNone(unknown.json()['data']['proxy'])
        missing = self._post('session/proxy', {})
        self.assertFalse(missing.json()['ok'])
        self.assertEqual(missing.json()['error']['code'], 'bad_request')

    def test_рынок_чтение_форма_как_в_контракте(self):
        expected = json.loads((CONTRACT / 'market-filters.ok.json').read_text(encoding='utf-8'))
        response = self._post('market/filters', expected['request'])
        self.assertTrue(response.json()['ok'])
        self.assertIn('version', response.json()['data'])
        self.assertIn('items', response.json()['data'])

    def _start_run_session(self, email, ea_account_id=None):
        account = Account.objects.filter(email=email).first()
        if account is not None:
            replace_members(self.folder, [account])
        start_folder(self.folder, worker=self.worker)
        RunEntry.objects.filter(email=email).update(state=RunEntry.STATE_QUEUED)
        payload = {
            'email': email,
            'client': {'engine': 'core-v2', 'version': '1', 'known_modes': []},
        }
        if ea_account_id is not None:
            payload['ea_account_id'] = ea_account_id
        started = self._post('session/start', payload)
        self.assertTrue(started.json()['ok'], started.json())
        return started.json()['data']['session']

    def test_start_находит_аккаунт_без_ea_id(self):
        pending = Account.objects.create(email='csv@x.com', name='CSV')
        self.assertIsNone(pending.ea_account_id)
        start_folder(self.folder, worker=self.worker)
        RunEntry.objects.filter(email='csv@x.com').update(state=RunEntry.STATE_QUEUED)
        response = self._post('session/start', {
            'email': 'csv@x.com',
            'client': {'engine': 'core-v2', 'version': '1', 'known_modes': []},
        })
        self.assertTrue(response.json()['ok'])
        self.assertTrue(response.json()['data']['account']['known'])
        self.assertEqual(response.json()['data']['account']['id'], pending.id)

    def test_bind_дописывает_id_к_строке_по_email(self):
        pending = Account.objects.create(email='csv@x.com', name='CSV')
        session = self._start_run_session('csv@x.com')
        response = self._post('session/bind', {
            'session': session,
            'ea_account_id': 55501,
            'account_name': 'CSV',
            'coins': 1200,
        })
        self.assertTrue(response.json()['ok'], response.json())
        pending.refresh_from_db()
        self.assertEqual(pending.ea_account_id, 55501)
        self.assertEqual(pending.balance, 1200)
        self.assertEqual(Account.objects.filter(email='csv@x.com').count(), 1)

    def test_bind_сохраняет_ea_id_длиннее_32_бит(self):
        pending = Account.objects.create(email='wide@x.com', name='Wide')
        session = self._start_run_session('wide@x.com')
        wide_id = 3_000_000_000
        response = self._post('session/bind', {
            'session': session,
            'ea_account_id': wide_id,
            'account_name': 'Wide',
            'coins': 500,
        })
        self.assertTrue(response.json()['ok'], response.json())
        pending.refresh_from_db()
        self.assertEqual(pending.ea_account_id, wide_id)
        self.assertEqual(pending.balance, 500)
        self.assertIsNotNone(pending.linked_at)

    def test_bind_не_плодит_дубль_если_id_уже_есть(self):
        session = self._start_run_session('a@b.com', 10011)
        response = self._post('session/bind', {
            'session': session,
            'ea_account_id': 10011,
            'account_name': 'Player',
            'coins': 50,
        })
        self.assertTrue(response.json()['ok'])
        self.assertEqual(Account.objects.filter(ea_account_id=10011).count(), 1)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, 50)

    def test_bind_конфликт_если_у_email_уже_другой_id(self):
        Account.objects.create(email='other@x.com', ea_account_id=70001)
        session = self._start_run_session('other@x.com', 70001)
        response = self._post('session/bind', {
            'session': session,
            'ea_account_id': 70002,
        })
        self.assertFalse(response.json()['ok'])
        self.assertEqual(response.json()['error']['code'], 'conflict')
        self.assertEqual(Account.objects.filter(email='other@x.com').count(), 1)
        self.assertEqual(Account.objects.get(email='other@x.com').ea_account_id, 70001)

    def test_bind_конфликт_если_id_занят_другим_email(self):
        Account.objects.create(email='fresh@x.com')
        session = self._start_run_session('fresh@x.com')
        response = self._post('session/bind', {
            'session': session,
            'ea_account_id': 10011,
        })
        self.assertFalse(response.json()['ok'])
        self.assertEqual(response.json()['error']['code'], 'conflict')
        self.assertIsNone(Account.objects.get(email='fresh@x.com').ea_account_id)

    def test_bind_ставит_linked_at_один_раз(self):
        pending = Account.objects.create(email='oldid@x.com', ea_account_id=90001)
        self.assertIsNone(pending.linked_at)
        session = self._start_run_session('oldid@x.com', 90001)
        first = self._post('session/bind', {'session': session, 'ea_account_id': 90001})
        self.assertTrue(first.json()['ok'])
        pending.refresh_from_db()
        first_at = pending.linked_at
        self.assertIsNotNone(first_at)
        again = self._post('session/bind', {'session': session, 'ea_account_id': 90001})
        self.assertTrue(again.json()['ok'])
        pending.refresh_from_db()
        self.assertEqual(pending.linked_at, first_at)

    def test_рынок_открыт_потом_закрыт_это_бан(self):
        session = self._start_run_session('a@b.com', 10011)
        opened = self._post('events/push', {
            'session': session,
            'events': [{'id': 'm-open', 'type': 'account.flag', 'data': {'market_open': True}}],
        })
        self.assertTrue(opened.json()['ok'])
        self.account.refresh_from_db()
        self.assertTrue(self.account.market_open)
        self.assertTrue(self.account.market_seen_open)
        self.assertFalse(self.account.ban)
        closed = self._post('events/push', {
            'session': session,
            'events': [{'id': 'm-close', 'type': 'account.flag', 'data': {'market_open': False}}],
        })
        self.assertTrue(closed.json()['ok'])
        self.account.refresh_from_db()
        self.assertFalse(self.account.market_open)
        self.assertTrue(self.account.ban)

    def test_рынок_сразу_закрыт_не_бан(self):
        session = self._start_run_session('a@b.com', 10011)
        self._post('events/push', {
            'session': session,
            'events': [{'id': 'm-first', 'type': 'account.flag', 'data': {'market_open': False}}],
        })
        self.account.refresh_from_db()
        self.assertFalse(self.account.market_open)
        self.assertFalse(self.account.ban)

    def test_credentials_по_email_без_id_отдаёт_totp(self):
        pending = Account.objects.create(email='csv@x.com')
        seed = 'JBSWY3DPEHPK3PXP'
        AccountLoginSecret.objects.create(
            account=pending,
            totp_seed=seed,
            ea_password='secret-pass',
        )
        session = self._start_run_session('csv@x.com')
        response = self._post('session/credentials', {'session': session})
        self.assertTrue(response.json()['ok'])
        self.assertEqual(response.json()['data']['email'], 'csv@x.com')
        self.assertEqual(response.json()['data']['ea_password'], 'secret-pass')
        self.assertTrue(pyotp.TOTP(seed).verify(response.json()['data']['code_ea'], valid_window=1))

    def _start_session_without_run(self, email):
        started = self._post('session/start', {
            'email': email,
            'client': {'engine': 'core-v2', 'version': '1', 'known_modes': []},
        })
        self.assertIsNone(started.json()['data']['run'])
        return started.json()['data']['session']

    def test_credentials_без_круга_с_этого_компьютера(self):
        seed = 'JBSWY3DPEHPK3PXP'
        AccountLoginSecret.objects.create(
            account=self.account,
            totp_seed='JBSW Y3DP EHPK 3PXP',
            ea_password='secret-pass',
        )
        session = self._start_session_without_run('a@b.com')
        response = self._post('session/credentials', {'session': session})
        self.assertTrue(response.json()['ok'], response.json())
        self.assertEqual(response.json()['data']['ea_password'], 'secret-pass')
        self.assertTrue(pyotp.TOTP(seed).verify(response.json()['data']['code_ea'], valid_window=1))

    def test_credentials_без_круга_с_чужого_ip_отказ(self):
        AccountLoginSecret.objects.create(account=self.account, ea_password='secret-pass')
        session = self._start_session_without_run('a@b.com')
        response = self.client.post(
            '/api/v1/session/credentials',
            data=json.dumps({'session': session}),
            content_type='application/json',
            REMOTE_ADDR='192.168.1.50',
        )
        self.assertFalse(response.json()['ok'])
        self.assertEqual(response.json()['error']['code'], 'not_in_run')
        self.assertNotIn('secret-pass', response.content.decode('utf-8'))

    def test_credentials_лимит_снимается_через_окно(self):
        session = self._start_session_without_run('a@b.com')
        with self.settings(CREDENTIALS_READS_MAX=2, CREDENTIALS_WINDOW_SEC=600):
            for _step in range(2):
                self.assertTrue(self._post('session/credentials', {'session': session}).json()['ok'])
            refused = self._post('session/credentials', {'session': session})
            self.assertEqual(refused.json()['error']['code'], 'rate_limited')
            BotSession.objects.filter(id=session).update(
                credentials_window_at=timezone.now() - timedelta(seconds=601),
            )
            self.assertTrue(self._post('session/credentials', {'session': session}).json()['ok'])

    def test_трафик_один_id_и_ноль_байт(self):
        session = self._start_run_session('a@b.com', 10011)
        payload = {
            'session': session,
            'events': [{
                'id': 'tr-1',
                'type': 'traffic.use',
                'at': '2026-12-01T12:00:00+03:00',
                'data': {'action': 'Ввод email', 'bytes': 12345, 'date': '2026-12-01'},
            }],
        }
        first = self._post('events/push', payload)
        second = self._post('events/push', payload)
        self.assertTrue(first.json()['ok'])
        self.assertEqual(first.json()['data']['accepted'], ['tr-1'])
        self.assertEqual(second.json()['data']['accepted'], ['tr-1'])
        self.assertEqual(TrafficUse.objects.count(), 1)
        row = TrafficUse.objects.get()
        self.assertEqual(row.bytes, 12345)
        self.assertEqual(row.action, 'Ввод email')
        self.assertEqual(row.ip, '127.0.0.1')
        self.assertEqual(row.account_id, self.account.id)
        zero = self._post('events/push', {
            'session': session,
            'events': [{
                'id': 'tr-0',
                'type': 'traffic.use',
                'at': '2026-12-01T12:01:00+03:00',
                'data': {'action': 'Ввод пароля', 'bytes': 0, 'date': '2026-12-01'},
            }],
        })
        self.assertEqual(zero.json()['data']['accepted'], ['tr-0'])
        self.assertEqual(TrafficUse.objects.count(), 1)
        self.account.refresh_from_db()
        self.assertFalse(self.account.ban)

    def test_снимок_пишет_баланс_и_связь_уже_есть(self):
        session = self._start_run_session('a@b.com', 10011)
        self.assertIsNone(self.account.linked_at)
        bound = self._post('session/bind', {
            'session': session,
            'ea_account_id': 10011,
            'coins': 1500,
        })
        self.assertTrue(bound.json()['ok'])
        self.account.refresh_from_db()
        self.assertIsNotNone(self.account.linked_at)
        self.assertEqual(self.account.balance, 1500)
        self.assertEqual(Account.objects.filter(email='a@b.com').count(), 1)
        snap = self._post('account/snapshot', {
            'session': session,
            'snapshot': {'coins': 2200},
        })
        self.assertTrue(snap.json()['ok'])
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, 2200)
        self.assertEqual(self.account.snapshot.coins, 2200)

    def test_действие_суток_пишет_карты_и_не_двоит_трафик(self):
        session = self._start_run_session('a@b.com', 10011)
        payload = {
            'session': session,
            'events': [{
                'id': 'day-preview-1',
                'type': 'day.action',
                'at': '2026-12-03T11:15:00+03:00',
                'data': {
                    'date': '2026-12-03',
                    'kind': 'preview_pack',
                    'status': 'opened',
                    'traffic_bytes': 1500000,
                    'total_day_bytes': 4000000,
                    'ip': '91.210.14.20',
                    'bought': False,
                    'summary_price': 3200,
                    'pack_price': 7500,
                    'cards': [
                        {'name': 'G. Xhaka', 'rating': 86, 'price': 1800, 'type': 'player'},
                    ],
                },
            }],
        }
        first = self._post('events/push', payload)
        second = self._post('events/push', payload)
        self.assertEqual(first.json()['data']['accepted'], ['day-preview-1'])
        self.assertEqual(second.json()['data']['accepted'], ['day-preview-1'])
        self.assertEqual(DailyAction.objects.count(), 1)
        action = DailyAction.objects.get()
        self.assertEqual(action.card_count, 1)
        self.assertEqual(action.payload['cards'][0]['name'], 'G. Xhaka')
        summary = AccountDailySummary.objects.get(account=self.account)
        self.assertEqual(summary.traffic_preview, 1500000)
        self.assertEqual(summary.total_traffic_bytes, 4000000)
        self.assertEqual(summary.preview_opened, 1)
        self.assertEqual(summary.preview_bought, 0)
        self.assertEqual(str(summary.last_ip), '91.210.14.20')
        sbc = self._post('events/push', {
            'session': session,
            'events': [{
                'id': 'day-sbc-1',
                'type': 'day.action',
                'at': '2026-12-03T11:40:00+03:00',
                'data': {
                    'date': '2026-12-03',
                    'kind': 'sbc',
                    'traffic_bytes': 800000,
                    'total_day_bytes': 4800000,
                    'attempts': [
                        {'name': 'Gold Upgrade', 'outcome': 'collected', 'priority': True},
                        {'name': '83 Rated', 'outcome': 'failed', 'reason': 'нет карт'},
                    ],
                },
            }],
        })
        self.assertEqual(sbc.json()['data']['accepted'], ['day-sbc-1'])
        summary.refresh_from_db()
        self.assertEqual(summary.sbc_collected, 1)
        self.assertEqual(summary.sbc_failed, 1)
        self.assertEqual(summary.traffic_sbc, 800000)
        self.assertEqual(SbcAttempt.objects.filter(account=self.account).count(), 2)

    def test_действие_суток_считает_непродаваемые_без_списка_карт(self):
        session = self._start_run_session('a@b.com', 10011)
        club = self._post('events/push', {
            'session': session,
            'events': [{
                'id': 'day-club-1',
                'type': 'day.action',
                'at': '2026-12-03T10:15:00+03:00',
                'data': {
                    'date': '2026-12-03',
                    'kind': 'club',
                    'status': 'dumped',
                    'traffic_bytes': 6000000,
                    'total_day_bytes': 6500000,
                    'untradeable_count': 140,
                    'cards': [
                        {'name': 'K. De Bruyne', 'rating': 91, 'price': 185000, 'type': 'player'},
                        {'name': 'G. Xhaka', 'rating': 84, 'price': 1400, 'type': 'player'},
                    ],
                },
            }],
        })
        self.assertEqual(club.json()['data']['accepted'], ['day-club-1'])
        action = DailyAction.objects.get(client_event_id='day-club-1')
        self.assertEqual(action.card_count, 142)
        self.assertEqual(len(action.payload['cards']), 2)
        self.assertEqual(action.payload['untradeable_count'], 140)
        summary = AccountDailySummary.objects.get(account=self.account)
        self.assertEqual(summary.club_cards, 142)
        self.assertEqual(summary.card_count, 142)
