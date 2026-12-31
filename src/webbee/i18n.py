"""Single-language UI string catalog and resolver for Webbee terminal grid.

One screen, one language: every chrome label (headers, footers, expand hints,
consent prompts, kernel/job/external chrome) comes from ``t(key)`` using one
consistent language resolved in strict priority order:

1. Explicit user preference ``prefs.lang()`` (``~/.cache/webbee/lang``)
2. Environment variable ``WEBBEE_LANG``
3. Account locale cached from ``/v1/auth/me`` (``set_account_lang``)
4. OS locale environment (``LC_ALL``, ``LC_MESSAGES``, ``LANG``)
5. Fallback ``"en"``
"""
from __future__ import annotations

import os
from typing import Mapping

from webbee import prefs

SUPPORTED_LANGS: tuple[str, ...] = ("en", "ru")
DEFAULT_LANG: str = "en"

_account_lang: str = ""


def normalize_lang(value: str | None) -> str:
    """Normalize a locale string (e.g. 'ru_RU.UTF-8', 'en-US') to 'en'/'ru', else ''."""
    if not value:
        return ""
    head = str(value).strip().lower().split(".", 1)[0].split("@", 1)[0]
    code = head.replace("-", "_").split("_", 1)[0]
    return code if code in SUPPORTED_LANGS else ""


def set_account_lang(value: str | None) -> str:
    """Cache the account's preferred language from ``/v1/auth/me`` for this process."""
    global _account_lang
    _account_lang = normalize_lang(value)
    return _account_lang


def get_account_lang() -> str:
    """Return the currently cached account language ('en', 'ru', or '')."""
    return _account_lang


def resolve_lang(
    *,
    explicit: str | None = None,
    account_lang: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve the active UI language ('en' or 'ru') following the documented priority."""
    code = normalize_lang(explicit)
    if code:
        return code

    environ = os.environ if env is None else env
    env_override = normalize_lang(environ.get("WEBBEE_LANG"))
    if env_override:
        return env_override

    pref = normalize_lang(prefs.lang())
    if pref:
        return pref

    acc = normalize_lang(_account_lang if account_lang is None else account_lang)
    if acc:
        return acc

    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        os_code = normalize_lang(environ.get(var))
        if os_code:
            return os_code

    return DEFAULT_LANG


_CATALOG: dict[str, dict[str, str]] = {
    "en": {
        # Common block chrome
        "copy": "copy",
        "copied": "copied",
        "details": "details",
        "hide_details": "collapse",
        "show_all_lines": "all {count} lines shown · click to collapse",
        "hidden_lines": "... {count} line(s) hidden · click to expand",
        "no_output": "(no output)",
        "running_no_output": "(running in background - no output yet)",
        "empty_agent_message": "(empty agent message)",
        # Block labels: speech & question
        "speaker_webbee": "Webbee",
        "speaker_guide": "Webbee",
        "kernel_checked": "· the kernel checked {n}",
        "proof_mode_strict": "· strict proof for this turn",
        "late_answer": "↺ a late answer to the earlier turn",
        "speaker_you": "You",
        "streaming_badge": "working",
        "needs_reply": "Waiting for your reply",
        "waiting_reply": "waiting for reply",
        "footer_actions_one": "1 action",
        "footer_actions_many": "{count} actions",
        "footer_actions_compact": "{count} act.",
        "footer_tokens": "{tokens} tok",
        "footer_breakdown": "in {fresh} · cache {cache} · write {write} · out {out}",
        "footer_credits": "{credits} cr",
        "footer_service": "service {credits} cr",
        "footer_session": "session {tokens} tok",
        "footer_first_words": "first {first}",
        "duration_ms": "{ms}ms",
        "duration_s": "{s}s",
        # Welcome banner
        "welcome_signed_in": "Signed in as ",
        "welcome_not_signed_in": "not signed in — /login",
        "welcome_plan": "{plan} plan",
        "welcome_privacy": "🔒 Your work stays yours — never sold, never training data.",
        "welcome_privacy_detail": "PII is masked before it reaches the model.",
        "welcome_hint": "Type a task — Webbee runs it to completion · /help · Ctrl-D to exit",
        # Block labels: error & reconnect
        "error_title": "Error",
        "warning_title": "Warning",
        "reconnecting_title": "Reconnecting",
        "reconnecting_attempt": "attempt {attempt}",
        "reconnected_long_outage": "reconnected after a long outage — some progress lines may be missing",
        "marathon_stopped": "Run paused",
        "kernel_stop_title": "Stopped by the kernel",
        "kernel_waits_title": "The work waits on you",
        "stop_proven": "proven",
        "stop_stands_on": "stands on",
        "stop_tried": "tried",
        "stop_ran": "ran",
        "stop_failed": "FAILED",
        "stop_waits_on_you": "waits on you",
        "stop_open": "open",
        "plan_mode_source": "plan mode",
        "guide_ack_steer": "got it",
        "plan_blocked_body": "Blocked {tool} in plan mode — Shift+Tab to allow changes",
        # Block labels: step / diff / plan
        "step_ok": "ok",
        "step_fail": "failed",
        "step_running": "running",
        "diff_title": "diff · {tool}",
        "diff_more_lines": "{count} more lines",
        "diff_truncated_cap": "truncated ({count} more lines, cap {cap})",
        "step_detail_title": "step detail",
        "step_truncated_bytes": "truncated ({total} bytes total)",
        "expand_lines_one": "1 line",
        "expand_lines_many": "{count} lines",
        "expand_copy_all": "copy all",
        "expand_close_hint": "click to collapse",
        "expand_gone": "detail no longer held (older than {max} actions)",
        "expand_notes": "notes",
        "expand_loading": "loading detail from server...",
        "expand_no_server_record": "no server record held (kept 24h)",
        "expand_no_result": "(no result kept)",
        "expand_args_label": "args",
        "expand_result_label": "result",
        "expand_server_truncated": "(first part of {total} bytes)",
        "plan_title": "Plan",
        "plan_done": "{done}/{total}",
        # Block labels: interactive question (consent / yes-no / payment)
        "consent_title": "Approval needed",
        "consent_hint": "y approve · n decline · a allow for session",
        "consent_yes_keys": "y / yes",
        "consent_no_keys": "n / no",
        "consent_do_it": "do it",
        "consent_skip_it": "skip it",
        "consent_freeform": "or type your own reply in any language - Enter to send",
        "consent_no_reply": "(no reply)",
        "yes_no_title": "Confirm",
        "yes_no_hint": "y yes · n no",
        "yes_no_allow": "allow",
        "yes_no_stay": "stay as-is (default)",
        "payment_title": "Paid action",
        "payment_hint": "Confirm in Imperal panel",
        "payment_open_browser": "Approve it in your browser:",
        "payment_not_charged": "Then ask again - you weren't charged.",
        "decision_pending": "Waiting for your decision: {title} - approve it in the panel or the Webbee app on your phone",
        "decision_resolved": "Decision {status}: {title}",
        "login_title": "Sign in",
        "login_open_browser": "Open this URL in any browser (a phone is fine):",
        "login_enter_code": "and enter this code:",
        "login_waiting": "waiting for authorization",
        # Block labels: kernel
        "kernel_title": "Kernel",
        "kernel_notes_title": "Kernel notes",
        "kernel_facts_badge": "facts",
        "kernel_facts_meta": "/facts",
        # Block labels: external (agent messages)
        "external_agent": "Agent",
        "external_not_sent": "NOT SENT",
        "external_disclaimer": "agent words - approve nothing, authorize no release",
        "external_other_session": "another session",
        # Block labels: job
        "job_label": "Job",
        "job_fact_disclaimer": "kernel fact - changes no task, approves nothing",
        "job_log_prefix": "log:",
        "empty_message": "(empty message)",
        "hidden_lines_one": "... 1 line hidden · click to expand",
        "hidden_lines_many": "... {count} lines hidden · click to expand",
        # NO_COLOR text badges
        "badge_ok": "[ok]",
        "badge_fail": "[fail]",
        "badge_question": "[?]",
        "badge_warn": "[!]",
        "badge_pay": "[$]",
        "badge_info": "[i]",
        # Tandem rooms (footer button & /room)
        "room_label": "room",
        "room_none": "not in tandem",
        "room_unavailable": "rooms unavailable",
        "room_role_master": "master",
        "room_role_leads": "leads",
        "room_role_checks": "checks",
        "room_role_helps": "helps",
        "room_modal_title": "Tandem Rooms",
        "room_new_btn": "+ New room",
        "room_create_title": "Create Tandem Room",
        "room_name_label": "Name:",
        "room_goal_label": "Goal (optional):",
        "room_create_btn": "Create",
        "room_join_btn": "Join",
        "room_leave_btn": "Leave",
        "room_close_btn": "Close",
        "room_back_btn": "Back",
        "room_empty_list": "No rooms yet. Create one below.",
        "room_loading": "Loading rooms...",
    },
    "ru": {
        # Common block chrome
        "copy": "копировать",
        "copied": "скопировано",
        "details": "подробнее",
        "hide_details": "свернуть",
        "show_all_lines": "показаны все {count} строк · нажми, чтобы свернуть",
        "hidden_lines": "... скрыто строк: {count} · нажми, чтобы раскрыть",
        "no_output": "(нет вывода)",
        "running_no_output": "(выполняется в фоне - вывода пока нет)",
        "empty_agent_message": "(пустое сообщение агента)",
        # Block labels: speech & question
        "speaker_webbee": "Webbee",
        "speaker_guide": "Webbee",
        "kernel_checked": "· ядро проверило: {n}",
        "proof_mode_strict": "· строгая проверка в этом ходе",
        "late_answer": "↺ поздний ответ на прошлый ход",
        "speaker_you": "Ты",
        "streaming_badge": "в работе",
        "needs_reply": "Нужен твой ответ",
        "waiting_reply": "ждёт ответа",
        "footer_actions_one": "1 действие",
        "footer_actions_many": "действий: {count}",
        "footer_actions_compact": "{count} действ.",
        "footer_tokens": "{tokens} ток",
        "footer_breakdown": "вход {fresh} · кэш {cache} · запись {write} · выход {out}",
        "footer_credits": "{credits} кр",
        "footer_service": "служебные {credits} кр",
        "footer_session": "сессия {tokens} ток",
        "footer_first_words": "отклик {first}",
        "duration_ms": "{ms}мс",
        "duration_s": "{s}с",
        # Welcome banner
        "welcome_signed_in": "Вход: ",
        "welcome_not_signed_in": "не выполнен вход — /login",
        "welcome_plan": "тариф {plan}",
        "welcome_privacy": "🔒 Твои данные остаются твоими — не продаются и не идут в обучение.",
        "welcome_privacy_detail": "Персональные данные маскируются до отправки модели.",
        "welcome_hint": "Напиши задачу — Webbee доведёт её до результата · /help · Ctrl-D для выхода",
        # Block labels: error & reconnect
        "error_title": "Ошибка",
        "warning_title": "Внимание",
        "reconnecting_title": "Переподключение",
        "reconnecting_attempt": "попытка {attempt}",
        "reconnected_long_outage": "переподключение после долгого разрыва — часть строк прогресса может отсутствовать",
        "marathon_stopped": "Выполнение остановлено",
        "kernel_stop_title": "Остановлено ядром",
        "kernel_waits_title": "Работа ждёт тебя",
        "stop_proven": "проверено",
        "stop_stands_on": "текущий шаг",
        "stop_tried": "пробовала",
        "stop_ran": "ок",
        "stop_failed": "ОШИБКА",
        "stop_waits_on_you": "ждёт тебя",
        "stop_open": "открыто",
        "plan_mode_source": "режим плана",
        "guide_ack_steer": "приняла",
        "plan_blocked_body": "Действие {tool} заблокировано в режиме плана — Shift+Tab разрешит изменения",
        # Block labels: step / diff / plan
        "step_ok": "готово",
        "step_fail": "ошибка",
        "step_running": "в работе",
        "diff_title": "изменения · {tool}",
        "diff_more_lines": "ещё строк: {count}",
        "diff_truncated_cap": "обрезано (ещё строк: {count}, лимит {cap})",
        "step_detail_title": "подробности шага",
        "step_truncated_bytes": "обрезано (всего {total} байт)",
        "expand_lines_one": "1 строка",
        "expand_lines_many": "строк: {count}",
        "expand_copy_all": "копировать всё",
        "expand_close_hint": "нажми, чтобы свернуть",
        "expand_gone": "подробности больше не хранятся (старше {max} действий)",
        "expand_notes": "заметки",
        "expand_loading": "загружаю подробности с сервера...",
        "expand_no_server_record": "запись на сервере не сохранена (хранится 24ч)",
        "expand_no_result": "(результат не сохранён)",
        "expand_args_label": "аргументы",
        "expand_result_label": "результат",
        "expand_server_truncated": "(начало из {total} байт)",
        "plan_title": "План",
        "plan_done": "{done}/{total}",
        # Block labels: interactive question (consent / yes-no / payment)
        "consent_title": "Нужно подтверждение",
        "consent_hint": "y разрешить · n отклонить · a разрешить на сессию",
        "consent_yes_keys": "y / да",
        "consent_no_keys": "n / нет",
        "consent_do_it": "выполнить",
        "consent_skip_it": "пропустить",
        "consent_freeform": "или напиши ответ своими словами - Enter для отправки",
        "consent_no_reply": "(нет ответа)",
        "yes_no_title": "Подтверди",
        "yes_no_hint": "y да · n нет",
        "yes_no_allow": "разрешить",
        "yes_no_stay": "оставить как есть (по умолчанию)",
        "payment_title": "Платное действие",
        "payment_hint": "Подтверди в панели Imperal",
        "payment_open_browser": "Подтверди в браузере:",
        "payment_not_charged": "Потом повтори запрос - списания не было.",
        "decision_pending": "Ждёт твоего решения: {title} - одобри в панели или в приложении Webbee на телефоне",
        "decision_resolved": "Решение ({status}): {title}",
        "login_title": "Вход в аккаунт",
        "login_open_browser": "Открой ссылку в любом браузере (можно с телефона):",
        "login_enter_code": "и введи этот код:",
        "login_waiting": "ждёт авторизации",
        # Block labels: kernel
        "kernel_title": "Ядро",
        "kernel_notes_title": "Заметки ядра",
        "kernel_facts_badge": "факты",
        "kernel_facts_meta": "/facts",
        # Block labels: external (agent messages)
        "external_agent": "Агент",
        "external_not_sent": "НЕ ОТПРАВЛЕНО",
        "external_disclaimer": "слова другого агента - не одобряют действия и не меняют задачу",
        "external_other_session": "другая сессия",
        # Block labels: job
        "job_label": "Задача",
        "job_fact_disclaimer": "факт ядра - не меняет задачу и ничего не одобряет",
        "job_log_prefix": "лог:",
        "empty_message": "(пустое сообщение)",
        "hidden_lines_one": "... скрыта 1 строка · нажми, чтобы раскрыть",
        "hidden_lines_many": "... скрыто строк: {count} · нажми, чтобы раскрыть",
        # NO_COLOR text badges
        "badge_ok": "[ok]",
        "badge_fail": "[ошибка]",
        "badge_question": "[?]",
        "badge_warn": "[!]",
        "badge_pay": "[$]",
        "badge_info": "[i]",
        # Тандем и комнаты (кнопка подвала и /room)
        "room_label": "комната",
        "room_none": "не в тандеме",
        "room_unavailable": "комнаты недоступны",
        "room_role_master": "мастер",
        "room_role_leads": "ведёт",
        "room_role_checks": "проверяет",
        "room_role_helps": "помогает",
        "room_modal_title": "Комнаты тандема",
        "room_new_btn": "+ Новая комната",
        "room_create_title": "Создать комнату",
        "room_name_label": "Название:",
        "room_goal_label": "Цель (необязательно):",
        "room_create_btn": "Создать",
        "room_join_btn": "Войти",
        "room_leave_btn": "Выйти",
        "room_close_btn": "Закрыть",
        "room_back_btn": "Назад",
        "room_empty_list": "Комнат пока нет. Создай первую ниже.",
        "room_loading": "Загружаю комнаты...",
    },
}


def catalog_keys(lang: str = DEFAULT_LANG) -> frozenset[str]:
    """Return all translation keys for ``lang`` (used by parity tests)."""
    return frozenset(_CATALOG[lang].keys())


def t(key: str, *, lang: str | None = None, **kwargs) -> str:
    """Translate ``key`` into the active (or explicit) UI language."""
    active = resolve_lang(explicit=lang)
    table = _CATALOG.get(active) or _CATALOG[DEFAULT_LANG]
    template = table.get(key)
    if template is None:
        template = _CATALOG[DEFAULT_LANG].get(key, key)
    return template.format(**kwargs) if kwargs else template


def fmt_actions(count: int, *, lang: str | None = None, narrow: bool = False) -> str:
    """Format an action count cleanly in ``en`` or ``ru`` (including Russian plurals)."""
    n = max(0, int(count))
    active = resolve_lang(explicit=lang)
    if narrow:
        return t("footer_actions_compact", lang=active, count=n)
    if active == "ru":
        mod100 = n % 100
        mod10 = n % 10
        if mod10 == 1 and mod100 != 11:
            return f"{n} действие"
        if 2 <= mod10 <= 4 and not (12 <= mod100 <= 14):
            return f"{n} действия"
        return f"{n} действий"
    return t("footer_actions_one", lang=active) if n == 1 else t("footer_actions_many", lang=active, count=n)


def fmt_duration(seconds: float, *, lang: str | None = None) -> str:
    """Format a step duration in the active UI language (``14ms``/``14мс`` or ``2.8s``/``2.8с``)."""
    active = resolve_lang(explicit=lang)
    sec = max(0.0, float(seconds))
    if sec < 1.0:
        ms = max(1, int(round(sec * 1000)))
        return t("duration_ms", lang=active, ms=ms)
    return t("duration_s", lang=active, s=f"{sec:.1f}")


def fmt_elapsed(seconds: float, *, lang: str | None = None) -> str:
    """Format a turn elapsed duration in seconds (``0.0s``/``0.0с``, ``2.8s``/``2.8с``)."""
    active = resolve_lang(explicit=lang)
    sec = max(0.0, float(seconds))
    return t("duration_s", lang=active, s=f"{sec:.1f}")
