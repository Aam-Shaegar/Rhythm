#!/usr/bin/env python3
"""Приёмка в одноразовом compose.local.yml. Создаёт два тестовых аккаунта."""
import argparse
import datetime as dt
import http.cookiejar
import json
import subprocess
import time
import urllib.error
import urllib.request
import uuid


def iso(moment):
    return moment.isoformat(timespec='seconds').replace('+00:00', 'Z')


def utc(timestamp):
    return dt.datetime.fromisoformat(timestamp.replace('Z', '+00:00')).astimezone(dt.timezone.utc)


def check_time(label, start, limit=2):
    elapsed = time.perf_counter() - start
    print(f'{label} — {elapsed * 1000:.1f} мс')
    assert elapsed <= limit, f'{label} превысило {limit} с'


def check_fields(record, fields):
    for key, expected in fields.items():
        actual = record[key]
        if key in ('due_at', 'start_at', 'end_at', 'recurrence_end'):
            actual = iso(utc(actual))
        assert actual == expected, (key, actual, expected)


class Client:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )
        self.token = ''

    def request(self, method, path, body=None, status=200, measure=None):
        headers = {'Content-Type': 'application/json'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        request = urllib.request.Request(
            'http://127.0.0.1:8088/api/v1' + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers, method=method,
        )
        start = time.perf_counter()
        try:
            response = self.opener.open(request, timeout=15)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            assert response.status == status, (method, path, response.status, status)
            data = response.read()
        if measure:
            check_time('R.1 ' + measure, start, 5 if path.startswith('/reports/') else 2)
        if status == 204:
            assert not data, (method, path, 'ожидалось пустое тело')
            return
        result = json.loads(data)
        if status >= 400:
            assert result['error'].strip() and result['message'].strip(), (method, path)
        return result


def sql(compose, query):
    return subprocess.check_output(
        compose + ['exec', '-T', 'postgres', 'sh', '-c',
                   'exec psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'],
        input=query, text=True, timeout=15,
    ).strip()


def register(client):
    name = 'accept' + uuid.uuid4().hex[:12]
    account = {'username': name, 'email': name + '@example.test', 'password': uuid.uuid4().hex}
    session = client.request('POST', '/auth/register', account, 201)
    client.token = session['access_token']
    user = session['user']
    check_fields(user, {'username': name, 'email': account['email']})
    assert client.request('GET', '/users/me')['id'] == user['id']
    return account, uuid.UUID(user['id'])


def check_auth(client, compose):
    for path in ('/tasks', '/events', '/reports/daily', '/users/me', '/reminders/settings'):
        client.request('GET', path, status=401)
    account, user_id = register(client)
    assert sql(compose, f"""
        SELECT length(password_hash) = 60 AND left(password_hash, 4) = '$2a$'
        FROM users WHERE id = '{user_id}';
    """) == 't'
    client.request('POST', '/auth/register', dict(account, username=account['username'] + '2'), 409)
    client.request('POST', '/auth/register', dict(account, email='other' + account['email']), 409)
    client.request('POST', '/auth/register', dict(account, password='1234567'), 400)
    client.request('POST', '/auth/login', {'email': account['email'], 'password': 'wrong'}, 401)
    for field in ('username', 'email'):
        credentials = {'email': account[field], 'password': account['password']}
        login = client.request('POST', '/auth/login', credentials, measure='Вход по ' + field)
        assert login['user_id'] == str(user_id)
        client.token = login['access_token']
        assert client.request('GET', '/users/me')['id'] == str(user_id)
    print('PASS F.1–2, S.1–2 — регистрация, bcrypt, вход двумя способами, 400/401/409')
    return user_id, {'email': account['email'], 'password': account['password']}


def check_task(client, deadline):
    task = {'title': 'А', 'due_at': iso(deadline), 'estimated_minutes': 5, 'importance': 1}
    for invalid in ({'title': ''}, {'title': 'А' * 201}, {'estimated_minutes': 4},
                    {'estimated_minutes': 481}, {'importance': 0}, {'importance': 4}):
        client.request('POST', '/tasks', {**task, **invalid}, 400)
    assert client.request('GET', '/tasks') == []
    start = time.perf_counter()
    created = client.request('POST', '/tasks', task, 201, 'Создание задачи')
    path = '/tasks/' + created['id']
    check_fields(client.request('GET', path), task)
    check_time('R.3 Создание и чтение задачи', start)
    task.update(title='Я' * 200, description='Проверить работу', estimated_minutes=480,
                importance=3, due_at=iso(deadline + dt.timedelta(hours=1)))
    start = time.perf_counter()
    client.request('PATCH', path, task, measure='Изменение задачи')
    check_fields(client.request('GET', path), task)
    check_time('R.3 Изменение и чтение задачи', start)
    print('PASS F.3–4, U.10 — название 1/200, длительность 5/480, важность 1/3 и выходы за границы')
    return path


def check_event(client, day):
    event = {'title': 'Встреча', 'start_at': iso(day), 'end_at': iso(day + dt.timedelta(hours=1))}
    client.request('POST', '/events', dict(event, end_at=event['start_at']), 400)
    assert client.request('GET', '/events') == []
    start = time.perf_counter()
    created = client.request('POST', '/events', event, 201)
    path = '/events/' + created['id']
    check_fields(client.request('GET', path), event)
    check_time('R.3 Создание и чтение события', start)
    event.update(title='Защита', description='Демонстрация',
                 start_at=iso(day + dt.timedelta(days=1, hours=2)),
                 end_at=iso(day + dt.timedelta(days=1, hours=3)))
    start = time.perf_counter()
    client.request('PATCH', path, event)
    check_fields(client.request('GET', path), event)
    check_time('R.3 Изменение и чтение события', start)
    client.request('PATCH', path, {'end_at': iso(day)}, 400)
    check_fields(client.request('GET', path), event)
    print('PASS F.3, F.5–6 — перенос с изменением всех полей, нулевой и отрицательный интервалы отклонены')
    return path


def check_isolation(owner, task_path, event_path, report):
    other = Client()
    register(other)
    assert other.request('GET', '/tasks') == []
    assert other.request('GET', '/events') == []
    check_fields(other.request('GET', report), {'total_tasks': 0, 'events_count': 0})
    for path in (task_path, event_path):
        original = owner.request('GET', path)
        other.request('GET', path, status=404)
        other.request('PATCH', path, {'title': 'Изменено'}, 404)
        other.request('DELETE', path, status=404)
        assert owner.request('GET', path) == original
    other.request('POST', '/auth/logout', {}, 204)
    print('PASS S.3 — у второго аккаунта пустые списки и отчёт, шесть ответов 404, данные владельца целы')


def check_queue(compose, user_id, expected):
    rows = sql(compose, f"""
        SELECT entity_type, extract(epoch FROM remind_at)::bigint FROM reminders
        WHERE user_id = '{user_id}' AND NOT is_sent ORDER BY entity_type, remind_at;
    """)
    assert rows.splitlines() == sorted(expected), rows


def check_reminders(client, compose, user_id, day):
    path = '/reminders/settings'
    assert client.request('GET', path) == {'task_offsets': [60, 0], 'event_offsets': [60, 0]}
    settings = {'task_offsets': [30, 0], 'event_offsets': [60, 30, 15, 5, 0]}
    assert client.request('PATCH', path, settings) == settings
    for invalid in ([0, 1, 2, 3, 4, 5], [15, 15], [-1], [525601]):
        client.request('PATCH', path, {'task_offsets': invalid}, 400)
    assert client.request('GET', path) == settings
    expected = []
    for kind, hour in (('task', 1), ('event', 2)):
        base = day + dt.timedelta(hours=hour)
        for offset in settings[kind + '_offsets']:
            expected.append(f'{kind}|{int(base.timestamp()) - 60 * offset}')
    check_queue(compose, user_id, expected)
    print('PASS F.11 — в очереди 2 напоминания для задачи и 5 для события, минуты проверены')


def check_reports(client, task_path, day):
    report = '/reports/daily?time_zone=UTC&date=' + str(day.date())
    client.request('GET', '/reports/daily?date=2026-02-30', status=400)
    client.request('POST', '/tasks', {'title': 'Ещё одна задача', 'due_at': iso(day)}, 201)
    client.request('PATCH', task_path + '/complete', {})
    completed = client.request('GET', task_path)
    assert completed['is_completed'] and completed['completed_at']
    repeated = client.request('PATCH', task_path + '/complete', {})
    assert utc(repeated['completed_at']) == utc(completed['completed_at'])
    expected = {'total_tasks': 2, 'completed_tasks': 1, 'completion_pct': 50,
                'completed_on_time': 1, 'completed_late': 0, 'events_count': 1}
    check_fields(client.request('GET', report, measure='Дневной отчёт'), expected)
    period = f'/reports/period?time_zone=UTC&from={day.date()}&to={(day + dt.timedelta(days=1)).date()}'
    days = client.request('GET', period, measure='Отчёт за два дня')
    assert len(days) == 2
    check_fields(days[0], expected)
    check_fields(days[1], {'total_tasks': 0, 'completed_tasks': 0, 'completion_pct': 0})
    print('PASS F.8, F.10 — 1 из 2, 50%, одно событие, соседний день 0%, неверная дата 400')


def check_series(client, year):
    first = dt.datetime(year, 1, 10, 12, tzinfo=dt.timezone.utc)
    dates = {
        'daily': [first.replace(day=11), first.replace(day=12)],
        'weekly': [first.replace(day=17), first.replace(day=24)],
        'monthly': [first.replace(month=2), first.replace(month=3)],
        'yearly': [first.replace(year=year + 1), first.replace(year=year + 2)],
    }
    for frequency, repeats in dates.items():
        task = {'title': frequency, 'due_at': iso(first), 'recurrence_type': frequency,
                'recurrence_end': iso(repeats[-1])}
        parent = client.request('POST', '/tasks', task, 201)
        check_fields(parent, task)
        children = [utc(item['due_at']) for item in client.request('GET', '/tasks')
                    if item.get('parent_task_id') == parent['id']]
        assert sorted(children) == repeats, (frequency, children)
    print('PASS F.9 — четыре серии по три даты, последняя дата включена')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True, help='Имя временного проекта Docker Compose')
    args = parser.parse_args()
    if not __debug__:
        parser.error('Для проверок запустите Python без оптимизации')
    compose = ['docker', 'compose', '-p', args.project, '-f', 'compose.local.yml']
    gateway = subprocess.check_output(compose + ['port', 'gateway', '80'], text=True).strip()
    if gateway != '127.0.0.1:8088':
        parser.error('Нужен изолированный локальный стек на 127.0.0.1:8088')
    client = Client()
    user_id, credentials = check_auth(client, compose)
    day = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=2)).replace(
        hour=12, minute=0, second=0, microsecond=0)
    task = check_task(client, day)
    client.request('POST', '/auth/logout', {}, 204)
    client = Client()
    client.token = client.request('POST', '/auth/login', credentials)['access_token']
    assert client.request('GET', task)['title'] == 'Я' * 200
    event = check_event(client, day - dt.timedelta(days=1))
    check_isolation(client, task, event, '/reports/daily?time_zone=UTC&date=' + str(day.date()))
    check_reminders(client, compose, user_id, day)
    check_reports(client, task, day)
    client.request('DELETE', event, status=204)
    client.request('GET', event, status=404)
    check_queue(compose, user_id, [f'task|{int(day.timestamp()) - 60 * n}' for n in (30, 0)])
    start = time.perf_counter()
    client.request('DELETE', task, status=204, measure='Удаление задачи')
    client.request('GET', task, status=404)
    check_time('R.3 Удаление и повторное чтение', start)
    print('PASS F.7, F.11, U.10 — удаление, отмена уведомлений о событии и выполненной задаче')
    check_series(client, day.year + 1)
    client.token = client.request('POST', '/auth/refresh', {})['access_token']
    client.request('POST', '/auth/logout', {}, 204)
    client.request('POST', '/auth/refresh', {}, 401)
    print('PASS F.12–14, U.13 — HTTP 200/201/204, ошибки с описанием, обновление сессии и выход')


if __name__ == '__main__':
    main()
