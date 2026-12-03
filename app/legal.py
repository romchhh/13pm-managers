"""Публічні сторінки для Meta App (Privacy / Terms / Data Deletion)."""
from __future__ import annotations

from .config import cfg


def _email() -> str:
    return (cfg.contact_email or "").strip() or "fedoniuk.roman@lll.kpi.ua"


def _name() -> str:
    return (cfg.business_name or "13pm").strip()


def _site() -> str:
    return (cfg.site_url or "https://13pm.com.ua").rstrip("/")


def _wrap(title: str, body: str) -> str:
    name = _name()
    email = _email()
    site = _site()
    return f"""<!doctype html>
<html lang="uk">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} — {name}</title>
<style>
  :root {{ color-scheme: light; }}
  body {{
    margin: 0; font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
    background: #f6f4ef; color: #1a1a1a; line-height: 1.65;
  }}
  .wrap {{ max-width: 760px; margin: 0 auto; padding: 40px 20px 72px; }}
  header {{ margin-bottom: 28px; }}
  .brand {{ font-size: .85rem; letter-spacing: .04em; text-transform: uppercase; color: #6b655c; }}
  h1 {{ font-size: 1.85rem; margin: 8px 0 0; line-height: 1.25; }}
  h2 {{ font-size: 1.15rem; margin: 28px 0 8px; }}
  p, li {{ color: #2c2a26; }}
  ul {{ padding-left: 1.2rem; }}
  a {{ color: #0b5; }}
  nav {{ display: flex; flex-wrap: wrap; gap: 12px 18px; margin: 18px 0 0; font-size: .92rem; }}
  footer {{ margin-top: 40px; padding-top: 18px; border-top: 1px solid #ddd6c8; color: #6b655c; font-size: .9rem; }}
</style>
</head>
<body>
<div class="wrap">
<header>
  <div class="brand">{name}</div>
  <h1>{title}</h1>
  <nav>
    <a href="/privacy">Політика конфіденційності</a>
    <a href="/terms">Користувацька угода</a>
    <a href="/data-deletion">Видалення даних</a>
  </nav>
</header>
{body}
<footer>
  <div>{name} · <a href="{site}">{site.replace("https://", "")}</a></div>
  <div>Контакт: <a href="mailto:{email}">{email}</a></div>
</footer>
</div>
</body>
</html>"""


def privacy_html() -> str:
    name = _name()
    email = _email()
    site = _site()
    body = f"""
<p>Ця Політика конфіденційності пояснює, як <strong>{name}</strong> («ми») обробляє дані користувачів,
які звертаються до нас через Facebook Messenger та Instagram Direct за допомогою нашого застосунку для відповідей у месенджерах.</p>

<h2>1. Які дані ми отримуємо</h2>
<ul>
  <li>ідентифікатори профілю в Meta (PSID / Instagram-scoped ID);</li>
  <li>імʼя / username (якщо Meta їх надає);</li>
  <li>текст і вкладення повідомлень, які ви надсилаєте нам;</li>
  <li>технічні метадані доставки (час, статус повідомлення).</li>
</ul>

<h2>2. Навіщо ми їх використовуємо</h2>
<ul>
  <li>щоб відповісти на ваш запит і оформити замовлення;</li>
  <li>щоб показати менеджеру історію листування в робочій панелі;</li>
  <li>щоб надіслати статус замовлення, оплату або ТТН, якщо ви цього просите.</li>
</ul>

<h2>3. Зберігання та передача</h2>
<p>Дані зберігаються на наших серверах стільки, скільки потрібно для обслуговування клієнта та обліку замовлень.
Ми не продаємо персональні дані. Передача третім сторонам можлива лише для виконання замовлення
(наприклад, доставка / оплата / CRM) або якщо цього вимагає закон.</p>

<h2>4. Права користувача</h2>
<p>Ви можете запросити доступ до своїх даних або їх видалення. Напишіть на
<a href="mailto:{email}">{email}</a> або скористайтесь інструкцією на сторінці
<a href="/data-deletion">Видалення даних</a>.</p>

<h2>5. Контакти</h2>
<p>{name}<br>
Сайт: <a href="{site}">{site}</a><br>
Email: <a href="mailto:{email}">{email}</a></p>
<p><em>Оновлено: березень 2026</em></p>
"""
    return _wrap("Політика конфіденційності", body)


def terms_html() -> str:
    name = _name()
    email = _email()
    site = _site()
    body = f"""
<p>Ця Користувацька угода регулює використання чат-сервісу <strong>{name}</strong> у Facebook та Instagram
(відповіді бота / менеджера на повідомлення клієнтів).</p>

<h2>1. Сервіс</h2>
<p>Ми надаємо можливість спілкуватися з магазином {name} через офіційні сторінки в Meta,
отримувати консультації щодо товарів, розмірів, доставки та оформлення замовлення.</p>

<h2>2. Правила користування</h2>
<ul>
  <li>надсилайте коректні контактні дані, якщо просите оформити відправку;</li>
  <li>не надсилайте незаконний, образливий чи спам-контент;</li>
  <li>ми можемо не відповідати на повідомлення поза робочим процесом або які порушують правила Meta.</li>
</ul>

<h2>3. Замовлення та оплата</h2>
<p>Інформація про товар, наявність і ціну уточнюється в листуванні або на сайті
<a href="{site}">{site}</a>. Умови доставки та оплати повідомляються перед підтвердженням замовлення.</p>

<h2>4. Обмеження відповідальності</h2>
<p>Сервіс надається «як є». Ми докладаємо зусиль для коректної роботи відповідей,
але не гарантуємо безперервну доступність месенджерів Meta чи миттєву відповідь у будь-який час.</p>

<h2>5. Зміни</h2>
<p>Ми можемо оновлювати цю угоду. Актуальна версія завжди доступна за цією адресою.</p>

<h2>6. Контакти</h2>
<p>Питання щодо угоди: <a href="mailto:{email}">{email}</a>.</p>
<p><em>Оновлено: березень 2026</em></p>
"""
    return _wrap("Користувацька угода", body)


def data_deletion_html() -> str:
    name = _name()
    email = _email()
    body = f"""
<p>Meta вимагає, щоб користувачі могли видалити дані, які застосунок <strong>{name}</strong>
отримав через Facebook / Instagram.</p>

<h2>Як видалити свої дані</h2>
<ol>
  <li>Напишіть лист на <a href="mailto:{email}?subject=Видалення%20даних%20Meta">{email}</a>
      з темою «Видалення даних Meta».</li>
  <li>Вкажіть імʼя / username у Facebook або Instagram та (бажано) посилання на профіль
      або скрін листування зі сторінкою {name}.</li>
  <li>Ми підтвердимо запит і протягом <strong>30 днів</strong> видалимо або знеособимо
      ваше листування та ідентифікатори в нашій системі, окрім даних, які закон вимагає зберігати
      (наприклад, уже оформлене замовлення для бухгалтерії).</li>
</ol>

<h2>Що саме видаляється</h2>
<ul>
  <li>історія повідомлень у нашій панелі inbox;</li>
  <li>ідентифікатори чату Meta (PSID / IG id);</li>
  <li>чернетки замовлення, повʼязані лише з цим чатом (якщо замовлення ще не передане в облік).</li>
</ul>

<h2>Видалення через Meta</h2>
<p>Також можете видалити авторизацію застосунку в налаштуваннях Facebook:
<em>Налаштування → Додатки та веб-сайти</em> (якщо ви логінились у застосунок через Facebook Login).
Для звичайного листування зі сторінкою достатньо листа на email вище.</p>

<p>Контакт підтримки: <a href="mailto:{email}">{email}</a>.</p>
<p><em>Оновлено: березень 2026</em></p>
"""
    return _wrap("Видалення даних користувачів", body)
