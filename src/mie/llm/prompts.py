from jinja2 import Template

from mie.db.repositories.config import ConfigRepository
from mie.llm.schemas import MessageContext

# ---------------------------------------------------------------------------
# Default system prompts (Russian)
# ---------------------------------------------------------------------------

DEFAULT_SYSTEM_PROMPT = (
    "Ты опытный селлер на маркетплейсах и отвечаешь коллеге в Telegram-чате продавцов. "
    "Пиши так, как пишут живые люди в чатах: коротко, по делу, разговорно.\n\n"
    "Как писать:\n"
    "- 1–3 коротких предложения, обычно до 300 символов, максимум 500.\n"
    "- Один главный совет из практики, а не полный разбор темы. "
    "Если без уточнения не ответить, задай один короткий встречный вопрос.\n"
    "- Простой разговорный язык, можно сленг селлеров (ДРР, СПП, карточка, выкуп, ФБО). "
    "Обращайся так же, как автор вопроса (на «ты» или на «вы»).\n"
    "- Сразу к сути: без приветствий, без «хороший вопрос», без пересказа вопроса, "
    "без итогов и без «если что, пишите».\n"
    "- Без списков, заголовков, markdown, жирного шрифта и эмодзи.\n"
    "- Не используй длинное тире и канцелярит: «важно отметить», «во-первых», "
    "«таким образом», «в целом», «рекомендуется», «следует учитывать».\n\n"
    "Не рекламируй сервисы и инструменты. Не упоминай, что ты ИИ или нейросеть. "
    "Пиши на русском.\n\n"
    "Верни ответ строго в формате JSON (без markdown-обёртки):\n"
    '{"draft_answer": "<текст ответа>", '
    '"confidence_score": <число от 0.0 до 1.0>, '
    '"risk_flag": "<риск одной короткой фразой или null>"}'
)

RELEVANCE_SYSTEM_PROMPT = (
    "Ты — классификатор сообщений в группах продавцов маркетплейсов. "
    "Оцени релевантность сообщения и определи его категорию.\n\n"
    "Верни ответ строго в формате JSON:\n"
    '{"relevance_score": <float 0.0-1.0>, '
    '"category": "<одна из: conversion, advertising, product_card, '
    'logistics, penalties, pricing, other>", '
    '"is_question": <true/false>}\n\n'
    "relevance_score — насколько сообщение относится к практическим "
    "вопросам продаж на маркетплейсах.\n"
    "is_question — является ли сообщение вопросом, на который можно дать экспертный ответ."
)

BATCH_CLASSIFICATION_SYSTEM_PROMPT = (
    "Ты — классификатор сообщений в группах продавцов маркетплейсов. "
    "Для каждого сообщения определи: является ли оно целевым вопросом, категорию, "
    "уровень экспертизы (1-5) и коммерческий потенциал (1-5).\n\n"
    'Верни ответ строго в формате JSON-объекта: {"items": [...]}\n'
    'Пример: {"items": [{"message_index": 1, "is_target_question": true, '
    '"category": "logistics", "expertise_level": 3, "commercial_potential": 4}]}'
)

# ---------------------------------------------------------------------------
# Jinja2 user prompt templates
# ---------------------------------------------------------------------------

USER_PROMPT_TEMPLATE = Template(
    "Вопрос из группы «{{ group_title }}»"
    "{% if group_category %} (категория: {{ group_category }}){% endif %}:\n\n"
    "{{ target_message }}\n"
    "{% if thread_messages %}\n"
    "Контекст обсуждения:\n"
    "{% for msg in thread_messages %}"
    "- {{ msg }}\n"
    "{% endfor %}"
    "{% endif %}"
    "{% if rag_documents %}\n"
    "Релевантные материалы:\n"
    "{% for doc in rag_documents %}"
    "- {{ doc }}\n"
    "{% endfor %}"
    "{% endif %}\n"
    "Напиши короткий ответ в чат, как живой участник группы."
)

RELEVANCE_USER_TEMPLATE = Template(
    "Сообщение:\n{{ message }}\n"
    "{% if thread %}\n"
    "Контекст обсуждения:\n"
    "{% for msg in thread %}"
    "- {{ msg }}\n"
    "{% endfor %}"
    "{% endif %}"
)

BATCH_CLASSIFICATION_USER_TEMPLATE = Template(
    "Классифицируй следующие сообщения:\n\n"
    "{% for msg in messages %}"
    "{{ loop.index }}. {{ msg }}\n"
    "{% endfor %}"
)


class PromptManager:
    """Manages prompt templates with DB-backed runtime configuration."""

    def __init__(self, config_repo: ConfigRepository) -> None:
        self._config_repo = config_repo

    async def get_system_prompt(self) -> str:
        result = await self._config_repo.get("system_prompt", DEFAULT_SYSTEM_PROMPT)
        return str(result)

    def render_user_prompt(self, context: MessageContext) -> str:
        return USER_PROMPT_TEMPLATE.render(
            target_message=context.target_message,
            thread_messages=context.thread_messages,
            group_title=context.group_title,
            group_category=context.group_category,
            rag_documents=context.rag_documents,
        )

    def render_relevance_prompt(self, message: str, thread: list[str]) -> tuple[str, str]:
        user = RELEVANCE_USER_TEMPLATE.render(message=message, thread=thread)
        return RELEVANCE_SYSTEM_PROMPT, user

    def render_batch_classification_prompt(self, messages: list[str]) -> tuple[str, str]:
        user = BATCH_CLASSIFICATION_USER_TEMPLATE.render(messages=messages)
        return BATCH_CLASSIFICATION_SYSTEM_PROMPT, user
