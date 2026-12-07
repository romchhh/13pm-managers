# 13pm Inbox — Facebook Messenger + Instagram Direct

Інбокс магазину тактичного одягу **13pm tactic** (13pm.com.ua): два агенти (Facebook та Instagram),
AI-менеджер каталогу / оплати / ТТН + адмін-панель. Усі переписки в одному місці, ручні відповіді,
перемикач **🤖 Бот / 👤 Людина** на кожну розмову.

**Підключення до Meta (токени, вебхуки, дозволи): [INSTRUCTIONS_META_API.md](INSTRUCTIONS_META_API.md)**

## Швидкий старт (без Facebook/Instagram, у режимі DRY_RUN)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # заповни ADMIN_USERNAME, ADMIN_PASSWORD та SESSION_SECRET
uvicorn main:app --port 8000
```

Інший термінал:

```bash
python scripts/simulate.py --channel facebook  --user 1001 --text "Привіт"
python scripts/simulate.py --channel instagram --user 2002 --text "Яка ціна?"
```

Відкрий http://localhost:8000 і увійди з `ADMIN_USERNAME` / `ADMIN_PASSWORD`.

Docker: `docker compose up -d --build`.

## Структура

```
main.py            FastAPI: вебхуки, API адмінки, SSE, авторизація
app/
  meta.py          підпис вебхуків, розбір подій, відправка, вікно 24 год
  db.py            SQLite (розмови, повідомлення, налаштування)
  defaults.py      заготовлені відповіді за замовчуванням
  agents/
    base.py        логіка відповіді (ключові слова → привітання → fallback)
    facebook.py    агент Facebook Messenger
    instagram.py   агент Instagram Direct
static/index.html  дашборд (один файл, без збірки)
scripts/simulate.py  імітація вебхука Meta
```

## Як працює бот

1. Правила за ключовими словами (редагуються в ⚙ окремо для Facebook та Instagram).
2. Перше повідомлення клієнта → привітання.
3. Інакше → відповідь за замовчуванням, не частіше ніж раз на N хвилин.
4. Коли оператор пише в розмову — бот у ній замовкає; поверни його кнопкою **🤖 Бот**.

## AI-менеджер (канонічна конфігурація)

Основний агент — `app/agent.py` (OpenAI + tools каталогу / оплати / НП).  
Архітектура workflow + LLM, guardrails, версійовані промпти: **[docs/AGENT_CANON.md](docs/AGENT_CANON.md)**.

- `OPENAI_API_KEY`, `OPENAI_MODEL` (на проді — **pin** конкретний snapshot моделі)
- Політики бізнесу: `instructions.txt`, база знань у адмінці
- Регресії: `tests/test_agent_canon.py`
- Інтеграція діалогів: `DRY_RUN=true python3 scripts/test_agent_dialogues.py`

Легасі правила за ключовими словами лишаються в `app/agents/` як fallback, якщо AI вимкнено.

## Обмеження стартера

- Одна сторінка Facebook + її Instagram (один `PAGE_ACCESS_TOKEN`). Для кількох клієнтів потрібне OAuth-підключення — див. розділ 10 інструкції.
- Лише текстові повідомлення.
- SQLite і один процес — достатньо для малих і середніх обсягів.
