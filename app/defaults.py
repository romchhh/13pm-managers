"""Заготовлені відповіді за замовчуванням. Все це можна змінити в адмінці (⚙ Налаштування)."""

DEFAULT_SETTINGS = {
    "auto_reply_enabled": True,
    # Нічний розклад (Київ): увімкнути о 23:00, вимкнути о 08:00
    "night_schedule_enabled": True,
    "ai_manager_enabled": True,
    "agent": {
        "name": "Максим",
        "model": "gpt-5.1",
        "temperature": 0.4,
        "top_p": 0.9,
        "max_tokens": 360,
        "presence_penalty": 0.1,
        "frequency_penalty": 0.2,
        "memory_messages": 12,
        "memory_enabled": True,
        # Канон: workflow + обмежений tool-loop (OpenAI/Anthropic)
        "max_tool_loops": 6,
        "input_guardrails": True,
        "stage_tool_filter": True,
    },
    "channels": {
        "facebook": {
            "welcome": "Привіт! 👋 Це магазин тактичного одягу 13pm tactic. Напишіть, що шукаєте — допоможемо з розміром і замовленням.",
            "fallback": "Дякуємо за повідомлення в 13pm! Менеджер магазину відповість вам найближчим часом.",
            "fallback_cooldown_min": 10,
            "rules": [
                {"keywords": ["привіт", "вітаю", "добрий день", "добрий вечір", "hello", "hi"],
                 "reply": "Привіт! 👋 Це 13pm tactic. Чим допомогти з одягом чи замовленням?"},
                {"keywords": ["дякую", "спасибі", "thanks"],
                 "reply": "Будь ласка! Якщо ще щось потрібно — пишіть 👌"},
            ],
        },
        "instagram": {
            "welcome": "Привіт! 👋 Це магазин тактичного одягу 13pm tactic. Напишіть, що шукаєте — допоможемо з розміром і замовленням.",
            "fallback": "Дякуємо за повідомлення в 13pm! Менеджер магазину відповість вам найближчим часом.",
            "fallback_cooldown_min": 10,
            "rules": [
                {"keywords": ["привіт", "вітаю", "добрий день", "добрий вечір", "hello", "hi"],
                 "reply": "Привіт! 👋 Це 13pm tactic. Чим допомогти з одягом чи замовленням?"},
                {"keywords": ["дякую", "спасибі", "thanks"],
                 "reply": "Будь ласка! Якщо ще щось потрібно — пишіть 👌"},
            ],
        },
    },
}
