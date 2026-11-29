"""Tests for unified single-language i18n catalog, language priority, and prefs.lang()."""
from __future__ import annotations

import string

import pytest

from webbee import i18n, prefs


def _field_names(template: str) -> set[str]:
    return {fname for _, fname, _, _ in string.Formatter().parse(template) if fname is not None}


def test_catalog_en_ru_full_parity():
    en_keys = i18n.catalog_keys("en")
    ru_keys = i18n.catalog_keys("ru")
    assert en_keys == ru_keys
    assert len(en_keys) >= 35

    for key in en_keys:
        en_val = i18n._CATALOG["en"][key]
        ru_val = i18n._CATALOG["ru"][key]
        assert en_val.strip(), f"empty en value for {key}"
        assert ru_val.strip(), f"empty ru value for {key}"
        assert _field_names(en_val) == _field_names(ru_val), (
            f"placeholder mismatch for {key}: en={_field_names(en_val)} ru={_field_names(ru_val)}"
        )


def test_resolve_lang_priority(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs, "_CACHE_DIR", str(tmp_path))
    i18n.set_account_lang(None)

    # 1. Default fallback is en
    assert i18n.resolve_lang(env={}) == "en"

    # 2. OS locale LC_ALL > LC_MESSAGES > LANG
    assert i18n.resolve_lang(env={"LANG": "ru_RU.UTF-8"}) == "ru"
    assert i18n.resolve_lang(env={"LANG": "ru_RU.UTF-8", "LC_ALL": "en_US.UTF-8"}) == "en"

    # 3. Account locale overrides OS locale
    assert i18n.resolve_lang(account_lang="ru-UA", env={"LANG": "en_US.UTF-8"}) == "ru"
    i18n.set_account_lang("ru")
    try:
        assert i18n.resolve_lang(env={"LANG": "en_US.UTF-8"}) == "ru"

        # 4. Persisted prefs.lang() overrides account_lang and OS locale
        assert prefs.set_lang("en") is True
        assert prefs.lang() == "en"
        assert i18n.resolve_lang(env={"LANG": "ru_RU.UTF-8"}) == "en"

        # 5. WEBBEE_LANG overrides persisted prefs.lang()
        assert i18n.resolve_lang(env={"WEBBEE_LANG": "ru", "LANG": "en_US.UTF-8"}) == "ru"

        # 6. Explicit argument overrides WEBBEE_LANG
        assert i18n.resolve_lang(explicit="en", env={"WEBBEE_LANG": "ru"}) == "en"
    finally:
        i18n.set_account_lang(None)


def test_prefs_lang_persistence_and_clear(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs, "_CACHE_DIR", str(tmp_path))
    assert prefs.lang() == ""

    assert prefs.set_lang("ru_RU.UTF-8") is True
    assert prefs.lang() == "ru"

    # Unsupported code rejected without clobbering existing setting
    assert prefs.set_lang("xx") is False
    assert prefs.lang() == "ru"

    # 'auto' clears stored preference
    assert prefs.set_lang("auto") is True
    assert prefs.lang() == ""


def test_translate_formatting_and_single_language(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs, "_CACHE_DIR", str(tmp_path))
    i18n.set_account_lang(None)

    assert i18n.t("needs_reply", lang="en") == "Waiting for your reply"
    assert i18n.t("needs_reply", lang="ru") == "Нужен твой ответ"
    assert i18n.t("footer_credits", lang="en", credits="0.10") == "0.10 cr"
    assert i18n.t("footer_credits", lang="ru", credits="0.10") == "0.10 кр"
    assert i18n.fmt_actions(1, lang="en") == "1 action"
    assert i18n.fmt_actions(3, lang="en") == "3 actions"
    assert i18n.fmt_actions(1, lang="ru") == "1 действие"
    assert i18n.fmt_actions(2, lang="ru") == "2 действия"
    assert i18n.fmt_actions(5, lang="ru") == "5 действий"
    assert i18n.fmt_actions(2, lang="ru", narrow=True) == "2 действ."
    assert i18n.fmt_duration(0.014, lang="ru") == "14мс"
    assert i18n.fmt_duration(2.8, lang="ru") == "2.8с"
    assert i18n.fmt_duration(2.8, lang="en") == "2.8s"
    assert i18n.t("unknown_key_xyz", lang="ru") == "unknown_key_xyz"
