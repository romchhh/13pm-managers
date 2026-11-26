# Підключення Facebook Messenger та Instagram Direct через Meta API

Покрокова інструкція для цього проєкту (`meta-inbox`). Станом на **26 листопада 2026**: остання версія Graph API — **v27.0** (вийшла 4 листопада 2026; v26.0 теж доступна). Версію можна змінити в `.env` (`GRAPH_VERSION`).

> **Важливо про назви в інтерфейсі.** Факти про API (ендпоїнти, дозволи, поля вебхуків, обмеження) звірені з офіційною документацією Meta. А ось назви кнопок і розділів у кабінеті developers.facebook.com Meta змінює дуже часто — якщо щось називається трохи інакше, орієнтуйся на слова **Messenger**, **Instagram**, **Webhooks**, **Permissions**.

---

## 0. Що знадобиться

| Що | Деталі |
|---|---|
| Сторінка Facebook (Page) | Ти — адміністратор (або маєш повний доступ). Потрібні задачі сторінки **MESSAGING** та **MODERATE**. |
| Акаунт Instagram | Тип **Professional** (Business або Creator). Особисті акаунти API не підтримують. |
| Зв'язок Instagram ↔ Page | Instagram-акаунт має бути привʼязаний до цієї Facebook-сторінки. |
| Акаунт розробника Meta | https://developers.facebook.com (під тим самим Facebook-профілем, що адмініструє сторінку). |
| Публічний HTTPS-URL | Meta шле вебхуки тільки на HTTPS. Локально — через ngrok / cloudflared. |

**Як працює схема.** Клієнт пише на сторінку / в Instagram → Meta шле POST на твій `/webhook` → сервер зберігає повідомлення, бот (за потреби) відповідає → оператор бачить усе в дашборді й може перехопити діалог. Відповіді йдуть через `POST /me/messages` з Page Access Token — **один токен сторінки працює і для Messenger, і для привʼязаного Instagram**.

Діалог завжди починає клієнт: першим написати користувачу Meta не дозволяє.

---

## 1. Підготуй Instagram-акаунт

1. Переведи акаунт у **Professional** (Instagram → Налаштування → Тип акаунта та інструменти → перемкнути на професійний акаунт → Business або Creator).
2. Привʼяжи його до Facebook-сторінки: у Facebook-сторінці *Налаштування → Повʼязані акаунти / Linked accounts → Instagram*, або в Instagram *Налаштування → Акаунти / Accounts Center*.
3. **Дозволь доступ до повідомлень зовнішнім інструментам.** Без цього API не побачить Direct. Шлях у застосунку Instagram приблизно такий: *Налаштування → Повідомлення та відповіді на історії (Messages and story replies) → Керування повідомленнями (Message controls) → Connected tools → увімкнути «Allow access to messages»*. Меню Instagram теж міняється — шукай саме **Connected tools** у налаштуваннях повідомлень.

---

## 2. Запусти сервер з публічним HTTPS

### Варіант A — швидкий тест з ноутбука

```bash
cd meta-inbox
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                  # заповниш у кроках нижче
uvicorn main:app --port 8000
```

У другому терміналі відкрий тунель:

```bash
ngrok http 8000          # або: cloudflared tunnel --url http://localhost:8000
```

Скопіюй виданий `https://….ngrok-free.app` — це твій публічний URL. Callback для Meta: `https://….ngrok-free.app/webhook`.

### Варіант B — VPS (Docker + nginx)

```bash
cp .env.example .env     # заповни, DRY_RUN=false, COOKIE_SECURE=true
docker compose up -d --build
```

`docker-compose.yml` слухає лише `127.0.0.1:8000`, назовні виставляє nginx:

```nginx
server {
    server_name inbox.example.com;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
    # живі оновлення адмінки (SSE) — не буферизуємо
    location /api/stream {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_buffering off;
        proxy_read_timeout 1h;
    }
}
```

HTTPS: `sudo certbot --nginx -d inbox.example.com`.

### Перша перевірка без Meta

З `DRY_RUN=true` у `.env` (за замовчуванням) нічого не відправляється в Meta — відповіді лише пишуться в базу та лог:

```bash
python scripts/simulate.py --channel facebook  --user 1001 --text "Привіт"
python scripts/simulate.py --channel instagram --user 2002 --text "Яка ціна?"
```

Відкрий `http://localhost:8000`, увійди з `ADMIN_USERNAME` / `ADMIN_PASSWORD` — побачиш обидві розмови.

---

## 3. Створи застосунок у Meta for Developers

1. https://developers.facebook.com → **My Apps → Create App**.
2. Тип / use case: обери бізнес-варіант і додай можливості **Messenger** та **Instagram messaging** (у різних версіях кабінету це «use cases» або «Products»).
3. **App settings → Basic**: скопіюй **App Secret** → у `.env`: `APP_SECRET=…`. Він потрібен для перевірки підпису вебхуків `X-Hub-Signature-256`: без нього сервер відхилить усі події.
4. Придумай довільний рядок для `VERIFY_TOKEN` у `.env` (наприклад, випадкові 20+ символів).

> Якщо використовуєш інструмент **Instagram setup** у App Dashboard — він автоматизує частину кроків 5–7 (токени й вебхуки) для акаунтів, якими ти володієш. Ручний шлях нижче теж працює.

---

## 4. Налаштуй вебхуки

Спочатку **сервер має працювати і бути доступним по HTTPS** — Meta одразу перевіряє URL.

### Messenger (Facebook)

1. App Dashboard → **Messenger → Messenger API settings → Webhooks** (або **Webhooks → Page**).
2. **Callback URL:** `https://твій-домен/webhook`
3. **Verify token:** значення `VERIFY_TOKEN` з `.env`.
4. **Verify and save.** (Сервер відповість на `GET /webhook?hub.challenge=…`. Якщо помилка — див. розділ «Типові проблеми».)
5. Підпишись на поля Page: **`messages`**, **`messaging_postbacks`**, **`message_echoes`** (останнє — щоб у дашборді з'являлись і відповіді, які ти надсилаєш напряму зі сторінки).

### Instagram

1. App Dashboard → **Webhooks**, обʼєкт **Instagram** (або в налаштуваннях Instagram messaging).
2. Той самий Callback URL і Verify token.
3. Підпишись на: **`messages`** та **`messaging_postbacks`**.

Meta надсилає вебхуки лише для застосунку у режимі **Live** або для акаунтів із роллю в застосунку — див. крок 9.

---

## 5. Дозволи (permissions)

Для цього проєкту потрібні:

| Дозвіл | Навіщо |
|---|---|
| `pages_messaging` | читати й відповідати в Messenger |
| `pages_show_list` | бачити список сторінок при видачі токена |
| `pages_manage_metadata` | підписка сторінки на вебхуки |
| `instagram_basic` | базовий доступ до Instagram-акаунта |
| `instagram_manage_messages` | читати й відповідати в Instagram Direct |
| `business_management` | залежність для перелічених вище (за документацією Meta) |

Поки застосунок у **Development** режимі, ці дозволи працюють для людей із роллю в застосунку (адмін / розробник / тестувальник) без App Review. Для роботи з «чужими» клієнтами потрібен App Review — крок 10.

---

## 6. Отримай Page Access Token

Токен треба вставити в `.env` → `PAGE_ACCESS_TOKEN=…`.

### Варіант 1 — швидко, для тесту

В App Dashboard у налаштуваннях Messenger біля твоєї сторінки натисни **Generate token** (або Graph API Explorer: обери застосунок → *Get Page Access Token* → дозволи з кроку 5 → обери сторінку). Такий токен зручний, але легко може бути короткоживучим.

### Варіант 2 — для продакшну (рекомендовано): System User

1. https://business.facebook.com → **Business Settings → Users → System users → Add** (роль Admin).
2. **Add assets:** додай свою Page (повний контроль) і свій застосунок.
3. **Generate new token** → обери застосунок → постав дозволи з кроку 5 → скопіюй токен (це токен системного користувача).
4. Отримай токен сторінки:
   ```bash
   curl -s "https://graph.facebook.com/v27.0/PAGE_ID?fields=access_token" \
        -H "Authorization: Bearer SYSTEM_USER_TOKEN"
   ```
   Значення `access_token` з відповіді — це і є `PAGE_ACCESS_TOKEN`.

### Перевір токен

Вставити його в https://developers.facebook.com/tools/debug/accesstoken : тип **Page**, потрібні дозволи на місці, `Expires: Never` (або дата далеко попереду). Якщо дата близька — отримай довгоживучий токен (Варіант 2).

> **Безпека:** токен = повний доступ до листування сторінки. Не комміть `.env`, не пересилай у месенджерах. Якщо токен потрапив у чужі руки — перегенеруй його.

---

## 7. Підпиши сторінку на застосунок

Це окремий і часто забутий крок — без нього події не прийдуть, навіть якщо вебхук «верифікований».

```bash
# Підписка (PAGE_TOKEN — це токен сторінки з кроку 6)
curl -X POST "https://graph.facebook.com/v27.0/PAGE_ID/subscribed_apps" \
     -H "Authorization: Bearer PAGE_TOKEN" \
     -d "subscribed_fields=messages,messaging_postbacks,message_echoes"

# Перевірка
curl "https://graph.facebook.com/v27.0/PAGE_ID/subscribed_apps" \
     -H "Authorization: Bearer PAGE_TOKEN"
```

`PAGE_ID` знайдеш так:

```bash
curl "https://graph.facebook.com/v27.0/me?fields=id,name" -H "Authorization: Bearer PAGE_TOKEN"
```

Перевірити, що Instagram привʼязаний до сторінки:

```bash
curl "https://graph.facebook.com/v27.0/PAGE_ID?fields=instagram_business_account" \
     -H "Authorization: Bearer PAGE_TOKEN"
```

Якщо у відповіді є `instagram_business_account.id` — звʼязок працює.

---

## 8. Заповни `.env` і перемкни бота «в бій»

```env
VERIFY_TOKEN=<твій рядок з кроку 3>
APP_SECRET=<App Secret з кроку 3>
PAGE_ACCESS_TOKEN=<токен сторінки з кроку 6>
GRAPH_VERSION=v27.0
ADMIN_USERNAME=admin
ADMIN_PASSWORD=<надійний пароль>
SESSION_SECRET=<python -c "import secrets; print(secrets.token_hex(32))">
COOKIE_SECURE=true          # коли панель по HTTPS
DRY_RUN=false               # ← тепер відповіді реально йдуть у Meta
SKIP_SIGNATURE_CHECK=false  # на проді завжди false
```

Перезапусти сервер (`docker compose up -d --build` або перезапуск uvicorn).

---

## 9. Режими застосунку і тестування

- **Development.** Бот отримує й відповідає на повідомлення від людей із роллю в застосунку. Додай тестових користувачів: **App roles → Roles** (Admin / Developer / Tester) і прийми запрошення з їхніх Facebook-акаунтів. Для Instagram у разі тестування також додай Instagram-акаунт тестувальника (**Instagram Testers** / роль у застосунку), якщо кабінет цього вимагає.
- **Live.** Потрібен для повідомлень від довільних користувачів. У документації Meta зазначено, що для сповіщень користувачів застосунку він має бути опублікований (Live). Для публікації знадобляться: **Privacy Policy URL** (у проєкті вже є сторінка `https://твій-домен/privacy` — відредагуй текст у `main.py` та задай `BUSINESS_NAME` і `CONTACT_EMAIL` у `.env`), категорія застосунку, іконка. Якщо ти працюєш лише зі **своїми** сторінками й акаунтами, App Review зазвичай не потрібен, а якщо вебхуки Instagram не приходять у Development — спробуй перевести застосунок у Live.

### Чек-лист тесту

1. З тестового акаунта напиши на сторінку у Messenger → у дашборді зʼявилась розмова з іконкою Facebook, прийшла автовідповідь.
2. З тестового Instagram-акаунта напиши в Direct бізнес-акаунту → розмова з іконкою Instagram.
3. У дашборді натисни **👤 Людина** (або просто напиши повідомлення — бот сам відключиться в цій розмові) → відповідь має дійти клієнту.
4. Натисни **🤖 Бот**, щоб повернути розмову автовідповідачу.
5. ⚙ → змінити тексти автовідповідей для Facebook та Instagram окремо.

---

## 10. App Review і робота з клієнтами (для агентства)

Цей проєкт — **один токен = одна сторінка + її Instagram**. Для кількох клієнтів потрібно:

1. **Advanced Access** до `pages_messaging` та `instagram_manage_messages` через **App Review** (скрінкаст, опис use case, привілейований доступ до тестового акаунта).
2. **Business Verification** твоєї компанії (або ФОП) у Meta Business Settings.
3. **OAuth-підключення клієнтських сторінок** (Facebook Login for Business / Business Login for Instagram): клієнт натискає «Підключити», дає дозвіл, твій сервер зберігає його Page token. Цього в стартовому проєкті **немає** — потрібна таблиця `accounts` із токенами на кожну сторінку та вибір токена за `entry.id` у вебхуку. Це наступний логічний крок; архітектура (`app/meta.py`) уже ізольована, щоб його додати.

Для **вікна понад 24 години** є функція **Human Agent**: дозволяє відповідати оператором до 7 днів після останнього повідомлення клієнта. Потребує схвалення в App Review; після схвалення постав `HUMAN_AGENT_TAG=true`.

---

## 11. Обмеження, які варто знати

| Обмеження | Що робити |
|---|---|
| **Вікно 24 години.** Відповісти можна лише протягом 24 годин після останнього повідомлення клієнта. | Дашборд показує жовте попередження й блокує поле вводу, коли вікно закрите. |
| **Клієнт пише першим.** Ініціювати розмову не можна. | — |
| **Ліміт довжини.** Messenger — 2000 символів, Instagram — 1000 **байт** (кирилиця ≈ 500 символів). | Сервер автоматично ділить довгі тексти на частини. |
| **Instagram: лише текст у цьому стартері.** Вкладення від клієнта показуються як `[вкладення: image]`. | Відправку/відображення медіа можна додати окремо. |
| **Ліміти запитів Meta.** Дуже інтенсивна розсилка може тимчасово вимкнути інбокс. | Не використовуй бота для масових розсилок. |

---

## 12. Типові проблеми

| Симптом | Причина / рішення |
|---|---|
| **«Callback URL або Verify Token не пройшли перевірку»** | Сервер не запущений / URL без HTTPS / `VERIFY_TOKEN` у Meta ≠ у `.env`. Перевір: `curl "https://домен/webhook?hub.mode=subscribe&hub.verify_token=ТВІЙ_ТОКЕН&hub.challenge=123"` має повернути `123`. |
| **Вебхуки приходять, але в лозі «невірним підписом»** | Неправильний `APP_SECRET` (має бути від того самого застосунку). Для Instagram використовується App Secret **цього ж** застосунку. |
| **Вебхуків немає зовсім** | 1) не виконано крок 7 (`subscribed_apps`); 2) не підписані поля `messages`; 3) для Instagram вимкнено «Allow access to messages» (крок 1); 4) застосунок у Development, а пише користувач без ролі; 5) Instagram не привʼязаний до сторінки. |
| **Помилка `(190)` при відправці** | Токен прострочений або відкликаний — отримай новий (крок 6). |
| **Помилка `(10)` / `(200)` — немає дозволу** | Не видано `pages_messaging` / `instagram_manage_messages`, або в користувача, що генерував токен, немає задач MESSAGING / MODERATE на сторінці. |
| **Помилка `(100)` «No matching user found»** | Відправляєш не на той ID. Для відповіді треба `sender.id` з вебхука (PSID для Facebook, IGSID для Instagram). Цей проєкт це робить сам. |
| **Помилка про «поза вікном» / `(10)` з підкодом 2018278** | Минуло понад 24 години. Дочекайся нового повідомлення від клієнта (або схваленого Human Agent). |
| **У дашборді немає імені, лише «Користувач …1234»** | Meta не віддала профіль (немає дозволу або приватність користувача). Це не впливає на роботу. |
| **Повідомлення дублюються** | Meta повторює вебхук, якщо не отримала 200 за кілька секунд. Сервер відповідає 200 одразу й ігнорує дублі за `mid` — перевір, що nginx не затримує відповідь. |

---

## 13. Безпека (чек-ліст)

- [ ] `.env` не в git (`.gitignore` це вже враховує).
- [ ] `SKIP_SIGNATURE_CHECK=false` на проді.
- [ ] `ADMIN_USERNAME`, сильний `ADMIN_PASSWORD`, унікальний `SESSION_SECRET`, `COOKIE_SECURE=true` під HTTPS.
- [ ] Адмінка доступна лише по HTTPS (опційно — додатково обмеж за IP в nginx).
- [ ] Регулярно роби бекап `data/inbox.db` — там усе листування.
- [ ] Політика конфіденційності відповідає реальності: ти зберігаєш листування клієнтів, тож зазнач це й надай спосіб видалення даних.

---

## Офіційна документація Meta

- Messenger Platform: https://developers.facebook.com/documentation/business-messaging/messenger-platform/overview
- Instagram Messaging — Get started: https://developers.facebook.com/documentation/business-messaging/instagram-messaging/get-started
- Instagram Webhooks: https://developers.facebook.com/documentation/instagram-platform/webhooks/setup
- Graph API Changelog (версії): https://developers.facebook.com/documentation/development/graph-api/changelog
- Access Token Debugger: https://developers.facebook.com/tools/debug/accesstoken
