# Production-деплой

Для первого знакомства используйте [локальный стек](../README.md#запуск-за-несколько-команд). Этот документ описывает production-файл `docker-compose.yml` и отдельный процесс выпуска через git.

## Устройство

Caddy принимает HTTP/HTTPS и направляет `/api/*` и `/healthz` в Go-backend, остальные запросы — в nginx со статическим frontend. PostgreSQL хранит данные, Redis используется приложением, `migrate` применяет схему до запуска backend. `backup` создаёт ежедневные архивы PostgreSQL.

Production Compose по умолчанию использует `Dockerfile.backend.runtime`: Linux-бинарник собирается локально и доставляется через git. Альтернатива — `BACKEND_DOCKERFILE=Dockerfile.backend` в серверном `.env`, тогда backend собирается из исходников на сервере.

## Первый запуск

```bash
git clone https://github.com/Aam-Shaegar/Rhythm.git
cd Rhythm
python3 scripts/init_env.py
```

Настройте **на сервере** `.env`:

```dotenv
SITE_ADDR=rhythm.example.com
CORS_ALLOWED_ORIGINS=https://rhythm.example.com
SECURE_REFRESH_COOKIE=true
LOGGER_LEVEL=INFO
# Необязательно: домен второго приложения, обслуживаемого общим Caddy.
GOCHAT_ADDR=
```

JWT-секреты и пароль PostgreSQL сгенерированы `init_env.py`. Для существующей БД сохраните её действующие реквизиты. Изменение пароля в `.env` само по себе не меняет пароль уже созданного PostgreSQL-пользователя.

Для HTTPS домен должен указывать на сервер, входящие порты 80/443 — быть открыты. Caddy управляет сертификатом. Web Push требует HTTPS и настроенных `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT`; пару можно получить через `make vapid`.

Production-конфигурация поддерживает общий прокси со вторым приложением GoChat и использует внешнюю сеть `edge`. Создайте её один раз, если ещё нет:

```bash
docker network inspect edge >/dev/null 2>&1 || docker network create edge
sha256sum -c build/rhytm.sha256
docker compose config -q
docker compose up -d --build
docker compose ps
curl -fsS https://rhythm.example.com/healthz
```

`/healthz` проверяет доступность процесса. Дополнительно проверьте вход, создание задачи и отчёт. Не публикуйте сгенерированный вывод конфигурации с секретами; для валидации используйте `config -q`.

## Подготовка выпуска

На машине разработки после изменений backend:

```bash
npm ci --prefix frontend
bash scripts/check_ml.sh
make backend-build
git add build/rhytm build/rhytm.sha256
# Закоммитьте исходники, миграции, бинарник и checksum вместе, затем git push.
```

`build/rhytm` — статический `linux/amd64` бинарник. Для ARM-сервера потребуется отдельная сборка и соответствующий образ. Frontend собирается на сервере из `package-lock.json` командой `npm ci`.

## Обновление сервера

Сначала сохраните текущий commit, серверный `.env`, предыдущий бинарник/образы и резервную копию БД. Конфигурация не доставляется через git.

**Первый переход со старой версии, где `.env` был tracked:** `git pull` может удалить файл с диска. До обновления сохраните оба `.env` вне каталога checkout с правами 600; после pull восстановите серверные значения. Не заменяйте их шаблоном. В новых версиях `.env` игнорируется.

```bash
# Выполните блок в отдельной оболочке Bash из каталога проекта.
set -e
archive=$(mktemp ../rhythm-before-update.XXXXXX)
docker compose exec -T postgres sh -c \
  'pg_dump -Z gzip -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$archive"
gzip -t "$archive"
mv "$archive" "$archive.sql.gz"

git pull --ff-only
sha256sum -c build/rhytm.sha256
docker compose config -q
docker compose build backend frontend
docker compose run --rm -T migrate
docker compose up -d
docker compose ps
docker compose logs --since 5m --tail 80 backend
curl -fsS https://rhythm.example.com/healthz
```

Не меняйте ветку сервера вслепую: сначала проверьте её историю и рабочее дерево. Не включайте `down -v` в обновление — эта команда удаляет volumes с данными. Миграции запускаются явно, чтобы ошибка схемы остановила обновление до перезапуска приложения.

## Резервные копии и восстановление

Сервис `backup` запускает `pg_dump` при старте и раз в сутки. PostgreSQL 16 записывает сжатый SQL во временный файл в томе `backup_data`. После успешного завершения и проверки gzip файл получает имя `rhytm-…sql.gz`. При ошибке сервис сохраняет предыдущие копии и через час повторяет попытку. `BACKUP_RETENTION_DAYS` задаёт число последних архивов, по умолчанию 7. Внеплановая копия тоже участвует в ротации.

После обновления скрипта перезапустите сервис командой `docker compose restart backup`. Проверьте журнал и скопируйте выбранный архив за пределы сервера.

```bash
docker compose logs --tail 10 backup
docker compose exec backup ls -lh /backups
# Подставьте имя из списка.
archive=rhytm-YYYYMMDDTHHMMSSZ-XXXXXX.sql.gz
docker compose cp "backup:/backups/$archive" "../$archive"
gzip -t "../$archive"
```

### Проверка восстановления

Для воспроизводимой проверки из корня проекта запустите `bash scripts/check_backup.sh`. Нужны Docker Compose v2, Bash, Make и gzip. Скрипт создаёт временный проект со своей БД, применяет миграции, сохраняет связанные записи пользователя, задачи, события и напоминания, затем сравнивает их с восстановленными. Ожидаемые ошибки в журнале относятся к проверкам недоступной БД, повреждения архива и отката SQL. Успешный прогон заканчивается тремя строками `PASS` и кодом 0.

### Восстановление выбранного архива

Создайте пустую БД с уникальным именем на экземпляре PostgreSQL с нужными ролями. В примере используется пользователь из серверного `.env`. Понадобится место в каталоге временных файлов хоста под распакованный SQL.

```bash
docker compose exec -T postgres sh -c 'createdb -U "$POSTGRES_USER" rhythm_restored'
make backup-restore file="../$archive" RESTORE_DB=rhythm_restored
docker compose exec -T postgres sh -c \
  'psql -U "$POSTGRES_USER" -d rhythm_restored -c "SELECT count(*) FROM tasks"'
```

Сверьте число записей и содержимое контрольных задач с исходными данными. При загрузке скрипт проверяет целостность gzip и наличие завершающей строки `pg_dump`. SQL выполняется в одной транзакции с откатом при ошибке. Если опустить `RESTORE_DB`, команда изменит БД из `POSTGRES_NAME`. Перед переключением приложения на восстановленную БД остановите запись и сохраните отдельную актуальную копию.

## Откат и ограничения

Для отката приложения используйте сохранённые commit/образы, совместимые с текущей схемой. Не запускайте миграции down автоматически: они могут удалять данные. Миграция ML №11 аддитивна; старую версию приложения можно вернуть, оставив добавленные таблицы. Её down удаляет ML-профили и снимки.

Нагрузочные пределы production не измерены. Мониторинг, метрики, алерты и измерение качества ML на реальной временной выборке остаются отдельными задачами. Логи ограничены Docker-ротацией; файловые логи backend внутри контейнера не являются долговечным хранилищем.
