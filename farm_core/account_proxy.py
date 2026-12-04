import logging

from farm_core.models import AccountProxy


def parse_proxy_line(line):
    text = (line or '').strip()
    if not text:
        raise ValueError('Пустая строка прокси')
    if '://' in text:
        text = text.split('://', 1)[1]
    login = ''
    password = ''
    if '@' in text:
        auth, address = text.rsplit('@', 1)
        login, _sep, password = auth.partition(':')
        host, port = _host_port(address)
    else:
        parts = text.split(':', 3)
        if len(parts) == 2:
            host, port = _host_port(text)
        elif len(parts) == 4:
            host, port = _host_port('%s:%s' % (parts[0], parts[1]))
            login, password = parts[2], parts[3]
        else:
            raise ValueError('Прокси пишется host:port:login:password или login:password@host:port')
    if not login and password:
        raise ValueError('У прокси пароль без логина')
    return {'host': host, 'port': port, 'login': login, 'password': password}


def _host_port(address):
    host, sep, raw_port = address.strip().rpartition(':')
    if not sep or not host:
        raise ValueError('У прокси нет порта')
    if any(ch.isspace() for ch in host) or '/' in host:
        raise ValueError('Адрес прокси с недопустимыми знаками')
    try:
        port = int(raw_port)
    except ValueError as error:
        raise ValueError('Порт прокси не число') from error
    if port < 1 or port > 65535:
        raise ValueError('Порт прокси вне 1..65535')
    return host, port


def save_account_egress(account, line, direct):
    if direct:
        if not account.direct_egress:
            account.direct_egress = True
            account.save(update_fields=['direct_egress'])
        save_account_proxy(account, '')
        logging.info('Аккаунт %s без прокси, прямой выход', account.email)
        return 'direct'
    saved = save_account_proxy(account, line)
    if account.direct_egress:
        account.direct_egress = False
        account.save(update_fields=['direct_egress'])
    return 'saved' if saved else 'cleared'


def save_account_proxy(account, line):
    text = (line or '').strip()
    if not text:
        deleted, _rows = AccountProxy.objects.filter(account=account).delete()
        if deleted:
            logging.info('Прокси аккаунта %s снят', account.email)
        return None
    parsed = parse_proxy_line(text)
    proxy, _created = AccountProxy.objects.update_or_create(account=account, defaults=parsed)
    logging.info('Прокси аккаунта %s: %s:%s', account.email, proxy.host, proxy.port)
    return proxy


def proxy_payload(account):
    if account is None:
        return None
    proxy = AccountProxy.objects.filter(account=account).first()
    if proxy is None:
        return None
    return {
        'host': proxy.host,
        'port': proxy.port,
        'login': proxy.login,
        'password': proxy.password,
    }
