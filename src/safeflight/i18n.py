"""Interface translations.

The Spanish text is the key: ``t("Despegar")`` returns it unchanged in Spanish
and looks it up in ``locales/<language>.toml`` otherwise. Values go in as named
fields, ``t("Altura {alt:.1f} m", alt=alt)``, so a translation can move them.

``N_("HISTÓRICA")`` marks a text that is kept untranslated as data (compared or
stored) and translated where it is shown, with ``t(value)``.

The language is chosen once per process: ``SAFEFLIGHT_LANG`` (``es``/``en``)
or the system language. The languages of Spain fall back to Spanish and any
other language to English. Console logs (``print``) are not translated.
"""

from __future__ import annotations

import locale
import os
import re
import subprocess
import sys
import tomllib
from functools import cache
from importlib.resources import files

SOURCE_LANGUAGE = "es"
LANGUAGES = ("es", "en")
LANG_ENV = "SAFEFLIGHT_LANG"
_SPANISH_FAMILY = {"es", "ca", "gl", "eu"}

_language: str | None = None


def system_languages() -> list[str]:
    """Preferred interface languages of the user, most preferred first (BCP 47-ish tags)."""
    tags: list[str] = []
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["defaults", "read", "-g", "AppleLanguages"],
                capture_output=True,
                text=True,
                timeout=2,
            ).stdout
            tags += re.findall(r'"?([A-Za-z]{2,3}(?:[-_][A-Za-z0-9]+)*)"?,?\s*$', out, re.M)
        except OSError, subprocess.SubprocessError:
            pass
    elif sys.platform == "win32":
        try:
            import ctypes

            lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            if name := locale.windows_locale.get(lcid):
                tags.append(name)
        except AttributeError, OSError:
            pass
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        for tag in os.environ.get(var, "").split(":"):
            if tag and tag not in ("C", "POSIX") and not tag.startswith("C."):
                tags.append(tag)
    return tags


def detect_language() -> str:
    forced = os.environ.get(LANG_ENV, "").strip().lower()[:2]
    if forced in LANGUAGES:
        return forced
    for tag in system_languages():
        code = tag.replace("-", "_").split("_")[0].lower()
        if code:
            return "es" if code in _SPANISH_FAMILY else code if code in LANGUAGES else "en"
    return SOURCE_LANGUAGE


def language() -> str:
    global _language
    if _language is None:
        _language = detect_language()
    return _language


def set_language(code: str) -> None:
    """Select the language for the texts created from now on (tests, start-up)."""
    global _language
    if code not in LANGUAGES:
        raise ValueError(f"Unsupported language {code!r}; expected one of {LANGUAGES}")
    _language = code


@cache
def catalog(code: str) -> dict[str, str]:
    """Translations of one language, keyed by the Spanish text (empty for Spanish)."""
    if code == SOURCE_LANGUAGE:
        return {}
    text = (files("safeflight") / "locales" / f"{code}.toml").read_text(encoding="utf-8")
    return tomllib.loads(text)


def t(text: str, /, **values) -> str:
    """Text in the current language; ``values`` fill its ``{name}`` fields."""
    out = catalog(language()).get(text, text)
    return out.format(**values) if values else out


def N_(text: str) -> str:
    """Mark a text for translation without translating it: it is translated where shown."""
    return text


def apply_to_page(page) -> None:
    """Give Flet's own widgets (date pickers, system dialogs) the interface language."""
    import flet as ft

    locales = {"es": ft.Locale("es", country_code="ES"), "en": ft.Locale("en", country_code="US")}
    page.locale_configuration = ft.LocaleConfiguration(
        supported_locales=list(locales.values()), current_locale=locales[language()]
    )
