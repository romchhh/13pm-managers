# Канонічна конфігурація AI-агента 13pm

Цей документ зводить **відкриті рекомендації** (OpenAI, Anthropic) до конкретної реалізації в `meta-inbox`.

## Джерела (достовірні публічні гайди)

| Тема | Ресурс |
|------|--------|
| Агенти: інструкції, tools, guardrails | [OpenAI — A practical guide to building agents](https://openai.com/business/guides-and-resources/a-practical-guide-to-building-ai-agents/) |
| Function calling | [OpenAI — Function calling](https://platform.openai.com/docs/guides/function-calling) |
| Промпти в коді, eval, pin моделі | [OpenAI — Prompt engineering](https://platform.openai.com/docs/guides/prompt-engineering) |
| Workflow vs agent, простота | [Anthropic — Building effective agents](https://www.anthropic.com/research/building-effective-agents) |
| Дизайн tools | [Anthropic — Writing tools for agents](https://www.anthropic.com/research/writing-tools-for-agents) |

## Архітектура в цьому репозиторії

**Workflow (код) + Agent (LLM)** — за класифікацією Anthropic:

```text
Inbound → assist / retail shortcuts (workflow)
       → agent.reply() deterministic (FAQ, розмір, оплата)
       → LLM loop лише для неоднозначних кейсів
       → handoff_human (людина)
```

| Шар | Файли | Що робить |
|-----|--------|-----------|
| Політики та промпт | `instructions.txt`, `app/prompts.py` (`PROMPT_VERSION`) | Routines з БЗ + версійований SYSTEM |
| Голос / фрази | `app/style.py`, `app/humanize.py` | Тон директу, антидублі |
| Воронка | `app/retail.py` | Стадії discover → pay |
| Meta automations | `app/automation.py` | Page echo, absorb, антидубль CTA |
| Guardrails | `app/guardrails.py` | Вхід, ризик tools, post-process виходу |
| Tools | `app/agent.py` + `app/agent_tools.py` | ≤17 tools; на хід — підмножина за стадією |
| Телеметрія | `agent_turns` у SQLite | loops, tools, prompt_version, latency |
| Eval | `tests/test_agent_canon.py` | Регресії guardrails / tool filter |

## Канонічні налаштування (адмінка + `app/defaults.py`)

| Параметр | Рекомендація | У нас |
|----------|----------------|-------|
| `model` | Pin snapshot у prod (`gpt-4.1-mini-…` або ваш) | `OPENAI_MODEL` + override в ⚙ |
| `temperature` | 0.2–0.4 для sales/support | `0.3` |
| `max_tokens` | Короткі відповіді в месенджері | `320–360` |
| Каталог | Періодичний sync з фіда | `CATALOG_SYNC_HOURS=4` |
| `max_tool_loops` | Обмежити agent loop (зупинка / fallback) | `6` |
| `memory_messages` | Вікно + summary старого | `12` |
| `input_guardrails` | Relevance + anti-injection | `true` |
| `stage_tool_filter` | Менше tools на хід (accuracy) | `true` |

## Guardrails (шари)

1. **Input** — `guardrails.input_blocked`: injection, надто довгі тексти.
2. **Workflow** — детерміновані гілки раніше LLM (менше галюцинацій).
3. **Tool safeguards** — `TOOL_RISK`; `create_payment` / `create_ttn` лише з `confirm` і повною чернеткою.
4. **Output** — `_scrub` (ціни), `guardrails.finalize_output` (тон, markdown).
5. **Human** — `handoff_human` + `mode=human` для high-risk тем.

## Що перевіряти в проді

- Таблиця `agent_turns`: зростання `loop_exhausted`, багато `high_risk_tools` без оплати.
- `scripts/conversation_audit.py` — дублі CTA (часто Meta page, не бот).
- Після зміни `app/prompts.py` — підняти `PROMPT_VERSION` і прогнати `pytest tests/`.

## Звʼязок з `instructions.txt`

Бізнес-правила магазину — у `instructions.txt` і базі знань.  
У директі тон задає `style.VOICE` («ваш/вам»); у бренд-документі може бути «Ви» — для чату пріоритет у `style.py`.