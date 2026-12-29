# Pulse CRM

Открытая CRM для команды продаж, которую можно развернуть на своём сервере.
В одном рабочем пространстве команда ведёт сделки, хранит контакты и историю
общения, назначает задачи и планирует повторные продажи.

[Руководство пользователя](docs/user-guide.md) ·
[Памятка по MAX и Android](docs/user-guide/max.md) ·
[Руководство администратора](docs/admin-guide.md) ·
[Журнал изменений](CHANGELOG.md)

## Возможности

- **Продажи.** Несколько воронок, канбан и список сделок, настраиваемые этапы,
  обязательные поля, теги и история покупок.
- **Клиенты.** Связанные карточки контактов и компаний, несколько телефонов
  и адресов почты, [поиск реквизитов по ИНН](docs/user-guide.md#company-inn)
  и [заполнение пустых полей через DaData](docs/user-guide.md#settings-dadata).
- **Общение.** Общие каналы Email, Telegram и MAX, [личная почта сотрудников](docs/user-guide.md#mail)
  по IMAP/SMTP, вебхуки и формы для сайта.
- **Поддержка в MAX.** [Заявки](docs/user-guide.md#support-tickets), персональные
  счётчики непрочитанных сообщений, [быстрые ответы](docs/user-guide.md#max-quick-replies)
  и [аналитика очередей](docs/user-guide.md#support-analytics).
- **На телефоне.** [Клиент для Android](docs/user-guide.md#android) открывает
  почту и другие разделы CRM, принимает фоновые уведомления через Firebase.
  [Сборка APK и AAB](docs/admin-guide.md#приложение-для-android) выполняется отдельно.
- **Задачи.** Напоминания о следующей покупке, журнал активности, правила
  оповещений и Web Push в [установленной PWA](docs/user-guide.md#pwa-install).
- **ИИ для руководителя.** Владелец может [подключить MCP-клиент](docs/user-guide.md#settings-mcp)
  для анализа продаж, задач и повторных покупок. С отдельного разрешения
  доступны проблемные сделки, их контакты и компании. Только чтение.
- **Доступ.** Роли владельца, администратора, менеджера и сотрудника.
  Для сотрудника доступ к сделкам, контактам и задачам ограничен назначением.
- **Перенос данных.** [Импорт из amoCRM](docs/runbooks/amocrm-cutover.md),
  загрузка продлений из XLSX и опциональная выгрузка сделок в XLSX.

## Локальный запуск

Установите Docker с Compose v2. По умолчанию используются порты 8000, 5432,
9000, 9001, 1025 и 8025. Выполните команды из корня проекта.

```bash
cp -n .env.example .env
docker compose up --build
```

Compose запустит [Pulse CRM](http://localhost:8000),
[документацию API](http://localhost:8000/docs), PostgreSQL,
[MinIO](http://localhost:9001) и [Mailpit](http://localhost:8025).
При первом запуске Docker соберёт MinIO из исходников.

> [!IMPORTANT]
> В [примере окружения](.env.example) используются общедоступные тестовые
> значения. Запускайте Compose в изолированной среде разработки с вымышленными
> данными. Для рабочего сервера создайте отдельные ключи и пароли.

### Создание первого владельца

1. Откройте [OpenAPI](http://localhost:8000/docs) и выберите
   `POST /api/v1/auth/bootstrap` → **Try it out**.
2. В заголовке `X-Bootstrap-Token` укажите значение `PULSE_BOOTSTRAP_TOKEN`
   из локального `.env`. Заполните `workspace_name`, `workspace_slug`, `email`,
   `full_name` и `password`. Используйте пароль длиной от 12 символов.
3. Нажмите **Execute** и войдите в CRM с созданной учётной записью.
   Создать рабочее пространство этим способом можно только один раз.

Остановить контейнеры с сохранением данных можно командой `docker compose down`.

## Разработка

Для знакомства с интерфейсом на демонстрационных данных достаточно Node.js 22.

```bash
cd frontend
npm ci
npm run dev
```

Чтобы работать с локальным API, оставьте в Docker только вспомогательные
сервисы. Запустите сервер из корня проекта в отдельном терминале.

```bash
cp -n .env.example .env
docker compose up -d postgres minio minio-init mailpit
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -e "backend[dev]"
set -a
source .env
set +a
alembic -c backend/alembic.ini upgrade head
uvicorn app.main:app --app-dir backend --reload
```

Затем перезапустите Vite из каталога `frontend` командой
`VITE_API_MODE=remote npm run dev`. Запросы к API будут направлены на порт 8000.

[Правила участия](CONTRIBUTING.md) содержат команды для запуска тестов,
проверки миграций и сборки. Для CI используются временные базы и тестовое
хранилище. Доступ к рабочим данным и ключ DaData для проверок не требуются.

## Развёртывание на сервере

[Dockerfile](Dockerfile) собирает React и FastAPI в один образ. Запустите
одну реплику с одним процессом Uvicorn на порту 8000 за HTTPS-прокси.
Потребуются PostgreSQL 17 или 18 и приватное S3-совместимое хранилище.
Фоновые задания выполняются в том же процессе, очередь хранится в PostgreSQL.

Передайте параметры при запуске контейнера. Пароли, токены и закрытые ключи
храните в хранилище секретов своей платформы.

| Переменная | Назначение |
|---|---|
| `PULSE_ENVIRONMENT` | `production` |
| `PULSE_DATABASE_URL` | Строка подключения к PostgreSQL через `postgresql+psycopg` |
| `PULSE_SECRET_KEY` | Независимый случайный секрет, например результат `openssl rand -hex 32` |
| `PULSE_INTEGRATION_ENCRYPTION_KEY` | Ключ шифрования подключений, например результат `openssl rand -base64 32` |
| `PULSE_INTEGRATION_ENCRYPTION_KEY_ID` | Имя активного ключа, по умолчанию `primary` |
| `PULSE_BOOTSTRAP_TOKEN` | Отдельный случайный токен длиной от 24 символов для создания владельца |
| `PULSE_COOKIE_SECURE` | `true` |
| `PULSE_ALLOWED_HOSTS` | JSON-массив разрешённых доменов, например `["crm.example.com"]` |
| `PULSE_JOB_RUNNER_ENABLED`, `PULSE_RUN_MIGRATIONS` | `true` для фоновых заданий и миграций при запуске |
| `PULSE_S3_ENDPOINT_URL`, `PULSE_S3_REGION`, `PULSE_S3_BUCKET` | Адрес сервиса, регион и имя приватного бакета |
| `PULSE_S3_ACCESS_KEY_ID`, `PULSE_S3_SECRET_ACCESS_KEY` | Реквизиты доступа приложения к бакету |

Проверьте `/health/live` и `/health/ready`. При первом запуске
[создайте владельца](docs/admin-guide.md#1-первый-запуск-и-bootstrap),
удалите `PULSE_BOOTSTRAP_TOKEN` и перезапустите приложение. Настройте
резервное копирование базы и файлов. Сохраните ключ шифрования подключений
и его идентификатор отдельно от базы.

### Дополнительные настройки

- **DaData.** Владелец или администратор может добавить API-ключ в
  **Настройки → Интеграции → DaData**. Проверка количества компаний выполняется
  локально. При поиске и заполнении реквизитов CRM отправляет в DaData ИНН.
- **Почта.** Задайте доверенные серверы IMAP и SMTP в
  [`PULSE_MAIL_ALLOWED_HOSTS`](docs/admin-guide.md#личные-почтовые-ящики-сотрудников).
- **Web Push.** Создайте комплект VAPID и задайте все три переменные
  по [инструкции](docs/admin-guide.md#pwa-web-push).
- **Уведомления Android.** [Настройте Firebase](docs/admin-guide.md#android-push)
  на сервере. Подключить отправку можно после выпуска APK.
- **Выгрузка сделок.** По умолчанию отключена. `PULSE_CRM_EXPORT_ENABLED=true`
  разрешает [экспорт в XLSX](docs/user-guide.md#deals-export) владельцу,
  администратору и менеджеру.
- **MCP.** По умолчанию отключён. После [проверки условий передачи
  данных](docs/admin-guide.md#mcp) задайте `PULSE_MCP_ENABLED=true`.
  Для ChatGPT настройте OAuth 2.1 с динамической регистрацией. Для Алисы AI
  с поддержкой API-токена используйте ручной токен владельца. Чтение карточек
  требует `PULSE_MCP_RECORDS_ENABLED=true` и отдельного решения владельца.

## Документация для разработчиков и администраторов

- [Архитектура](docs/architecture.md) и [выбор единого приложения](docs/adr/0001-single-webapp.md)
- [Пример развёртывания на Timeweb](docs/runbooks/timeweb-production.md)
- [Дизайн-система](docs/design/design-system.md)
- [Политика безопасности](SECURITY.md)

## Лицензия

Pulse CRM распространяется по лицензии [Apache License 2.0](LICENSE).
