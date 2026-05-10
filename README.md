# Unio Bot

Telegram-бот для поиска партнёров по коллаборациям. Соединяет **креаторов** (фотографы, дизайнеры, видеографы, SMM и др.) с **бизнесом** в формате свайп-ленты.

## Возможности

- Регистрация как креатор или бизнес с заполнением профиля
- Свайп-лента анкет с лайками и пропусками
- Мэтч при взаимном лайке — оба пользователя получают уведомление с контактом
- Покупка дополнительных лайков через YooKassa

## Команды

| Команда | Описание |
|---|---|
| `/start` | Регистрация / вход |
| `/feed` | Смотреть анкеты |
| `/profile` | Мой профиль |
| `/buy` | Купить лайки |
| `/help` | Справка |

## Установка

```bash
git clone https://github.com/daaamnIT/unio.git
cd unio
python -m venv venv
source venv/bin/activate
pip install -r bot/requirements.txt
```

## Конфигурация

Создайте два файла в корне проекта (они в `.gitignore` — не коммитить):

**`bot_token.py`**
```python
token = 'ВАШ_TELEGRAM_BOT_TOKEN'
```

**`yookassa.py`**
```python
id = 'ВАШ_SHOP_ID'
token = 'ВАШ_SECRET_KEY'
```

Либо передайте токен через переменную окружения:
```bash
export BOT_TOKEN=ВАШ_TELEGRAM_BOT_TOKEN
```

## Запуск

```bash
cd bot
python bot.py
```

## Стек

- [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot) 20.7
- [aiosqlite](https://github.com/omnilib/aiosqlite) — асинхронная SQLite БД
- [YooKassa Python SDK](https://github.com/yoomoney/yookassa-sdk-python) — приём платежей
