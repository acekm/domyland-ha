# Домиленд HA

Интеграция Home Assistant для разовых пропусков «Домиленд»

> **Неофициальная интеграция.** Интеграция использует API мобильного приложения: при изменении любых параметров на стороне Домиленда интеграция перестанет работать. Используйте только со своим аккаунтом и на свой риск.

## Зачем

В приложении Домиленд нет автоматизаций, а интеграция с умными колонками у меня не работала.
При использовании только для создания пропусков штатное приложение крайне избыточно и содержит много неиспользуемых функций (и рекламы).

Эта интеграция упрощает процесс и позволяет реализовать сценарии, автоматизации напрямую из Home Assistant.

## Что умеет

- **Вход через Яндекс ID по QR-коду** прямо в мастере настройки HA, выбор
  квартиры, если их несколько. Повторный вход и смена аккаунта без потери
  сущностей.
- **Создание пропусков:**
  - курьер пешком (Яндекс Доставка, Яндекс Еда, Яндекс Лавка, OZON, ВкусВилл,
    Купер, Перекресток или свое название службы);
  - гость пешком;
  - гость на автомобиле: временный пропуск с госномером, моделью и типом
    машины (легковой, грузовой до 1,5 т, 1,5–3 т, 3–7 т, свыше 7 т, мотоцикл);
  - доставка на автомобиле;
  - такси.
- **Пропуск на дату:** время прибытия можно указать до 60 дней вперед. По
  умолчанию пропуск заказывается на текущее время.
- **Статусы пропусков:** последний пропуск, активные, пропуска за сегодня,
  время последнего прибытия.
- **События для автоматизаций:** создан, принят, прибыл, отбыл, отменен. После
  перезапуска HA события повторно не срабатывают, отметки старше 30 минут
  автоматизации не запускают.
- **Сущности для дашборда:** формы «гость» и «авто», список прошлых
  посетителей, выбор и отмена пропуска.

## Как это работает

### Вход

```
Home Assistant ──QR-код──▶ passport.yandex.ru ◀── вы подтверждаете вход на телефоне
       │
       │  сессия Яндекса → OAuth-токен Яндекс ID
       ▼
mobileproxy.passport.yandex.net
       │
       │  токен Яндекса → сессия Домиленд
       ▼
customer-api.domyland.ru
```

1. Интеграция запрашивает у Яндекс ID QR-код входа. Вы сканируете его
   телефоном, где уже выполнен вход в нужный аккаунт Яндекса, и подтверждаете.
2. После подтверждения Яндекс выдает OAuth-токен аккаунта. Токен получается тем
   же способом, что в [AlexxIT/YandexStation](https://github.com/AlexxIT/YandexStation).
3. Интеграция один раз передает этот токен Домиленду (`/auth/yandex/scenario`)
   и получает в ответ токен сессии Домиленд.
4. Если в аккаунте несколько квартир, вы выбираете одну.

### Почему Домиленду нужен токен Яндекса

При входе через Яндекс ID аккаунт Домиленд привязан к аккаунту Яндекса. API
Домиленд ждет в каждом запросе два токена: токен сессии Домиленд и токен
Яндекса (заголовок `x-yandex-oauth`). Так делает официальное приложение, и
интеграция повторяет его поведение. Без токена Яндекса API Домиленда не работает.

### Что и куда передается

| Куда | Что | Когда |
|---|---|---|
| `passport.yandex.ru`, `mobileproxy.passport.yandex.net` | запрос QR-кода, проверка подтверждения, получение токена и логина аккаунта | только при входе |
| `customer-api.domyland.ru` | токен Яндекса, токен Домиленд, идентификаторы квартиры и дома | в каждом запросе |
| `customer-api.domyland.ru` | данные пропуска: вид, ФИО гостя, госномер, модель машины, служба доставки, время, комментарий | при создании пропуска |

Других адресов нет: ни телеметрии, ни сторонних серверов, ни серверов автора.
Перенаправления HTTP отключены, поэтому запрос не уйдет на другой адрес.

### Где хранятся данные

| Что | Где |
|---|---|
| Токен Яндекса, токен Домиленд, квартира | config entry: `/config/.storage/core.config_entries` |
| Номера пропусков и уже обработанные отметки истории | `/config/.storage/domyland_ha.<entry_id>` |
| Статусы, ФИО гостей, госномера | состояния и атрибуты сущностей, история HA |

### Насколько это безопасно

- Home Assistant хранит config entry **без шифрования**. Токены можно прочитать
  из папки `/config/.storage` и из любой резервной копии HA. Шифруйте резервные
  копии и не выкладывайте их содержимое.
- **Токен Яндекса дает доступ ко всему аккаунту Яндекса**, а не только к
  Домиленду. Используйте интеграцию только на своем сервере HA, к которому нет
  доступа у посторонних.
- Атрибуты пропусков содержат то же, что показывает приложение, включая ФИО
  гостей и номера машин. Это видно всем пользователям вашего HA и сохраняется в
  истории (большие списки `passes` и `recent` из истории исключены).
- Удаление интеграции стирает данные из HA, но токены у Яндекса и Домиленда
  продолжают действовать. Чтобы отозвать токен Яндекса, завершите
  соответствующий вход в настройках безопасности Яндекс ID.
- Об уязвимостях: [SECURITY.md](SECURITY.md).

## Требования

- Home Assistant **2026.11** или новее (проверено на 2026.11.0).
- Аккаунт Домиленд со входом через Яндекс ID.

## Установка

Интеграция ставится в Home Assistant как стороннее дополнение.

### Через Marketplace (бывший HACS)

1. Откройте Настройки → Marketplace
2. В меню Marketplace выберите добавление своего репозитория и укажите:
   - адрес: `https://github.com/acekm/domyland-ha`
   - тип: **Integration**
3. Найдите в списке «Домиленд HA», нажмите «Скачать» и перезапустите Home
   Assistant.

### Вручную

1. Скачайте архив **Source code (zip)** со страницы
   [Releases](https://github.com/acekm/domyland-ha/releases) и распакуйте его.
2. Скопируйте папку `custom_components/domyland_ha` из архива в
   `/config/custom_components/` на сервере Home Assistant (если папки
   `custom_components` нет, создайте ее).
3. Перезапустите Home Assistant.

## Сущности

Устройство называется «Домиленд». Ниже entity_id, которые HA обычно создает;
у вас они могут отличаться, проверьте в Настройки → Сущности.

| Сущность | entity_id | Что показывает или делает |
|---|---|---|
| Последний пропуск | `sensor.domilend_last_pass` | статус; заголовок, вид, служба, история; иконка службы |
| Активные пропуска | `sensor.domilend_active_passes` | число неоконченных; список в атрибуте `passes` |
| Пропусков сегодня | `sensor.domilend_passes_today` | число созданных сегодня; 10 последних в атрибуте `recent` |
| Последнее прибытие | `sensor.domilend_last_arrival` | время системной отметки «Прибыл» |
| Событие пропуска | `event.domilend_pass_event` | `created`, `accepted`, `arrived`, `departed`, `cancelled` |
| Прошлые посетители | `select.domilend_previous_visitors` | недавние гости, машины и службы |
| Заказать выбранного на сегодня | `button.domilend_order_selected_for_today` | повтор выбранного посетителя |
| ФИО гостя | `text.domilend_guest_name` | форма пешего гостя |
| Заказать гостя на сегодня | `button.domilend_order_guest_for_today` | заказ по форме гостя |
| Госномер, Модель авто, Тип авто | `text.domilend_plate_number`, `text.domilend_car_model`, `select.domilend_car_type` | форма гостя на машине |
| Заказать авто на сегодня | `button.domilend_order_car_for_today` | заказ по форме авто |
| Выбранный пропуск | `select.domilend_selected_pass` | выбор активного пропуска |
| Отменить выбранный пропуск | `button.domilend_cancel_selected_pass` | отмена выбранного |
| Обновить пропуска | `button.domilend_refresh_passes` | внеочередной опрос |

## Действия

| Действие | Пример данных | Ответ |
|---|---|---|
| `domyland_ha.create_pass` | `kind: courier`, `service: ВкусВилл` | `pass_id` |
| `domyland_ha.cancel_pass` | `pass_id: "12345678"` | `status` |
| `domyland_ha.repeat_pass` | `pass_id: "12345678"` | новый `pass_id` |

Виды (`kind`): `courier`, `guest` (нужно `name`), `car` (`reg_number`, `car_model`,
`car_type`), `delivery_car` (`service`, `reg_number`), `taxi` (`reg_number`).
Службу доставки можно выбрать из каталога или указать свое название. Время
прибытия (`arrive`) необязательно: по умолчанию текущее, максимум через 60 дней.
Если запрос ушел, а ответа нет, действие возвращает ошибку «исход неизвестен» и
запрос не повторяет: проверьте пропуск в приложении.

Пропуск гостю на машине на конкретную дату:

```yaml
action: domyland_ha.create_pass
data:
  kind: car
  reg_number: А123БВ777
  car_model: Kia Rio
  car_type: "1"          # 1 легковой … 6 мотоцикл
  arrive: "2026-12-05 18:00:00"
  comment: Гость на ужин
response_variable: result
```

## Примеры карточек дашборда

### Кнопки «пропуск курьеру»

```yaml
type: grid
columns: 3
square: false
cards:
  - type: button
    name: ВкусВилл
    icon: mdi:moped-outline
    tap_action:
      action: perform-action
      perform_action: domyland_ha.create_pass
      data:
        kind: courier
        service: ВкусВилл
      confirmation:
        text: Заказать пропуск курьеру ВкусВилл?
  - type: button
    name: Яндекс Лавка
    icon: mdi:moped-outline
    tap_action:
      action: perform-action
      perform_action: domyland_ha.create_pass
      data:
        kind: courier
        service: Яндекс Лавка
      confirmation:
        text: Заказать пропуск курьеру Яндекс Лавки?
  - type: button
    name: OZON
    icon: mdi:package-variant-closed
    tap_action:
      action: perform-action
      perform_action: domyland_ha.create_pass
      data:
        kind: courier
        service: OZON
      confirmation:
        text: Заказать пропуск курьеру OZON?
```

### Формы «гость» и «авто», повтор прошлого посетителя

```yaml
type: vertical-stack
cards:
  - type: entities
    title: Гость пешком
    entities:
      - text.domilend_guest_name
      - button.domilend_order_guest_for_today
  - type: entities
    title: Гость на машине
    entities:
      - text.domilend_plate_number
      - text.domilend_car_model
      - select.domilend_car_type
      - button.domilend_order_car_for_today
  - type: entities
    title: Повторить
    entities:
      - select.domilend_previous_visitors
      - button.domilend_order_selected_for_today
```

### Активные пропуска и отмена

```yaml
type: vertical-stack
cards:
  - type: markdown
    title: Активные пропуска
    content: |
      {% for p in state_attr('sensor.domilend_active_passes', 'passes') or [] %}
      - **{{ p.title }}** · {{ p.status }} · #{{ p.pass_id }}
      {% else %}
      Активных пропусков нет
      {% endfor %}
  - type: entities
    entities:
      - sensor.domilend_last_pass
      - sensor.domilend_last_arrival
      - select.domilend_selected_pass
      - button.domilend_cancel_selected_pass
      - button.domilend_refresh_passes
```

## Примеры автоматизаций

### Пропуск курьеру по уведомлению на Android

Служба доставки присылает на телефон уведомление «курьер в пути», и Home
Assistant сразу заказывает пропуск. Нужно приложение Home Assistant Companion
для Android с датчиком «Последнее уведомление»:

1. В приложении: Настройки → Companion App → Управление датчиками →
   «Последнее уведомление» (Last notification). Включите датчик и дайте доступ
   к уведомлениям.
2. В настройках датчика заполните **белый список** (Allow list) приложениями
   доставки. Без него в HA попадают все ваши уведомления, включая сообщения и
   коды из банков.
3. Дождитесь уведомления от службы доставки и посмотрите в атрибутах датчика
   `sensor.<телефон>_last_notification` значения `package`, `android.title` и
   `android.text`. По ним настраиваются условия ниже.

```yaml
alias: "Домиленд: пропуск курьеру по уведомлению"
description: Заказывает пропуск, когда приложение доставки пишет, что курьер в пути.
triggers:
  - trigger: state
    entity_id: sensor.phone_last_notification   # ваш телефон
conditions:
  - condition: state
    entity_id: sensor.phone_last_notification
    attribute: package
    state: ru.vkusvill                           # пакет приложения из атрибута package
  - condition: template
    value_template: >
      {% set n = trigger.to_state.attributes %}
      {{ 'курьер' in ((n['android.title'] or '') ~ ' ' ~ (n['android.text'] or '')) | lower }}
actions:
  - action: domyland_ha.create_pass
    data:
      kind: courier
      service: ВкусВилл
    response_variable: result
    continue_on_error: true
  - action: notify.mobile_app_phone
    data:
      title: >
        {{ 'Пропуск заказан' if result is defined and result.pass_id is defined
           else 'Пропуск не заказан' }}
      message: >
        {{ 'Курьер ВкусВилл, заявка #' ~ result.pass_id
           if result is defined and result.pass_id is defined
           else 'Проверьте пропуск в приложении Домиленд' }}
mode: single
```

## Дисклеймер

- Выгружаются только 10 последних пропусков.
- Время событий берется из строки сервера (по Москве).
- Кнопки на дашборде заказывают пропуск на сегодня; пропуск на другую дату
  создается действием `create_pass` с `arrive`.
- Обновление идет опросом; push-события Домиленд не используются.
- Вход, требующий выбора аккаунта или регистрации в Домиленд, не поддерживается (возможно, поддержку можно добавить, но негде протестировать).

Я не программист, я лишь хотел себе автоматизацию :)

## Лицензия и ссылки

MIT, см. [LICENSE](LICENSE). Вход через Яндекс ID по QR-коду сделан по образцу
[AlexxIT/YandexStation](https://github.com/AlexxIT/YandexStation) (тоже MIT),
см. [NOTICE.md](NOTICE.md).
