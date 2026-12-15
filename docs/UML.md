# UML-диаграммы «Ритма»

[Техническое задание](REQUIREMENTS.md) определяет ожидаемое поведение. Диаграммы показывают связи объектов и порядок вызовов в веб-клиенте и API. Размещение серверных компонентов описано в [архитектуре](ARCHITECTURE.md).

## Классы предметной области

Имена классов и полей соответствуют структурам Go в [модулях приложения](../internal/features/). На схеме оставлены поля, влияющие на расписание, напоминания и отчёты. У каждой задачи и каждого события один владелец.

```mermaid
classDiagram
    direction TB
    class User {
        UUID ID
        string Username
        string Email
    }
    class Task {
        UUID ID
        string Title
        Time DueAt
        bool IsCompleted
        Time CompletedAt
        RecurrenceType RecurrenceType
        Time RecurrenceEnd
        UUID ParentTaskID
        CompletedLate() bool
        OverdueAt(now) bool
    }
    class Event {
        UUID ID
        string Title
        Time StartAt
        Time EndAt
    }
    class ReminderSettings {
        int[] TaskOffsets
        int[] EventOffsets
    }
    class Reminder {
        UUID EntityID
        string EntityType
        Time RemindAt
        bool IsOverdue
        bool IsSent
    }
    class DailyReport {
        Time Date
        int TotalTasks
        int CompletedTasks
        float64 CompletionPct
        int EventsCount
    }
    User "1" --> "0..*" Task : задачи
    User "1" --> "0..*" Event : события
    User "1" --> "0..1" ReminderSettings : настройки
    Task "0..1" --> "0..*" Task : повторы
    Task "0..1" -- "0..*" Reminder : срок
    Event "0..1" -- "0..*" Reminder : начало
    DailyReport ..> Task : по сроку
    DailyReport ..> Event : по началу
```

- Для отдельной задачи `ParentTaskID` пуст. Каждый экземпляр серии ссылается на исходную задачу. Даты завершения и конца серии заполняются при наличии соответствующего действия или настройки.
- У напоминания ровно один источник. Пара `EntityType` и `EntityID` указывает либо на задачу, либо на событие. При отсутствии сохранённых настроек действуют интервалы по умолчанию.
- `DailyReport` вычисляется по запросу для одного аккаунта и дня. Пунктирные стрелки показывают зависимости для расчёта.

## Вход и доступ к профилю

**F.2, U.8, S.1–S.3.** Браузер передаёт один идентификатор и пароль. Проверка пароля выполняется на сервере. Идентификатор владельца профиля API получает из проверенного токена.

```mermaid
sequenceDiagram
    actor U as Пользователь
    participant UI as Веб-клиент
    participant API as Go API
    participant DB as PostgreSQL
    U->>UI: Ввести логин или почту и пароль
    UI->>API: POST /auth/login
    API->>DB: Найти аккаунт по имени или почте
    DB-->>API: Запись или пустой результат
    opt Аккаунт найден
        API->>API: Сравнить пароль с хешем bcrypt
    end
    alt Аккаунт найден и пароль верен
        API->>DB: Сохранить хеш токена обновления
        API-->>UI: 200, access JWT и HttpOnly-cookie
        UI->>API: GET /users/me с access JWT
        API->>API: Проверить JWT и извлечь ID
        API->>DB: Прочитать профиль по ID
        DB-->>API: Профиль
        API-->>UI: 200, данные профиля
        UI-->>U: Открыть приложение
    else Неверные данные
        API-->>UI: 401 Unauthorized
        UI-->>U: Неверный логин или пароль
    end
```

Здесь и далее пути приведены относительно `/api/v1`. См. [вход и выдачу токенов](../internal/features/users/service/register.go) и [обновление профиля в клиенте](../frontend/src/auth/AuthContext.tsx).

## Создание задачи и напоминаний

**F.3, F.4, F.9, F.11, U.10, U.14.** Клиент выбирает режим повтора и конечную дату. Сервер сохраняет каждый экземпляр отдельной записью. Диаграмма показывает успешный сценарий с действующей сессией.

```mermaid
sequenceDiagram
    participant UI as Веб-клиент
    participant T as Сервис задач
    participant R as Напоминания
    participant DB as PostgreSQL
    UI->>T: POST /tasks
    T->>DB: Сохранить исходную задачу
    T->>R: ScheduleForTask
    R->>DB: Прочитать интервалы пользователя
    R->>DB: Добавить будущие напоминания
    opt Заданы тип и конец повтора
        T->>DB: Получить экземпляры серии
        loop Пока следующий срок входит в серию
            T->>DB: Сохранить задачу с ParentTaskID
            T->>R: ScheduleForTask для экземпляра
            R->>DB: Прочитать настройки и добавить напоминания
        end
    end
    T->>T: Запросить обновление приоритетов
    T-->>UI: 201 Created, исходная задача
    UI->>UI: Показать подтверждение
```

Панель в браузере формирует список сама. Очередь в PostgreSQL используется для Web Push. В обоих случаях интервалы задаются в настройках аккаунта.

```mermaid
sequenceDiagram
    participant UI as Веб-клиент
    participant API as Go API
    participant DB as PostgreSQL
    participant W as Обработчик push
    participant P as Служба Web Push
    UI->>API: Получить задачи, события и интервалы
    API->>DB: Прочитать данные владельца
    DB-->>API: Данные для панели
    API-->>UI: Задачи, события и настройки
    UI->>UI: Вычислить и вывести уведомления
    opt Настроен Web Push и есть подписка
        W->>DB: Выбрать напоминания к отправке и подписки
        DB-->>W: Напоминания и адреса доставки
        W->>P: Передать уведомление
        alt Служба приняла сообщение
            P-->>W: Успех
            W->>DB: Отметить отправку
        else Временная ошибка доставки
            P-->>W: Ошибка
            W->>W: Повторить после освобождения записи
        end
    end
```

См. [формирование серии](../internal/features/tasks/service/tasks.go), [панель уведомлений](../frontend/src/notifications.ts) и [серверную обработку напоминаний](../internal/features/reminders/service/reminders.go).

## Завершение задачи и дневной отчёт

**F.8, F.10, F.12–F.14, U.12, S.3.** Пользователь отмечает задачу выполненной и открывает отчёт за день её срока. Для чужого идентификатора API возвращает тот же статус, что для отсутствующей задачи.

```mermaid
sequenceDiagram
    participant UI as Веб-клиент
    participant T as Сервис задач
    participant D as Сервис отчётов
    participant DB as PostgreSQL
    UI->>T: PATCH /tasks/{id}/complete
    T->>DB: Найти задачу по ID
    DB-->>T: Запись или пустой результат
    alt Задача принадлежит пользователю
        opt Задача ещё активна
            T->>DB: Сохранить статус и время завершения
            T->>DB: Удалить напоминания задачи
            T->>T: Запросить обновление приоритетов
        end
        T-->>UI: 200 OK, выполненная задача
    else Чужая или отсутствующая задача
        T-->>UI: 404 Not Found
    end
    UI->>D: GET /reports/daily, дата и часовой пояс
    D->>D: Вычислить границы местных суток
    D->>DB: Получить задачи владельца по сроку
    DB-->>D: Задачи
    D->>DB: Получить события владельца по началу
    DB-->>D: События
    D->>D: Посчитать выполнение, опоздания и процент
    D-->>UI: 200 OK, DailyReport
    UI->>UI: Показать выполненные, оставшиеся и процент
```

Операции с БД показаны через сервисы без промежуточных вызовов репозиториев. См. [расчёт отчёта](../internal/features/reports/service/reports.go) и [вывод показателей](../frontend/src/screens/ReportsScreen.tsx).
