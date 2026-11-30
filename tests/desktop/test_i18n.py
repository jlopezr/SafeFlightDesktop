"""Interface translations (safeflight.i18n, src/safeflight/locales/*.toml)."""

import ast
import string
import subprocess
import sys

import pytest
from desktop_paths import ROOT

from safeflight import i18n

SRC = ROOT / "src" / "safeflight"


def source_texts() -> dict[str, str]:
    """Literal first argument of every t()/N_() call in src, with one place it is used."""
    found = {}
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("t", "N_")
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                found.setdefault(node.args[0].value, f"{path.relative_to(ROOT)}:{node.lineno}")
    return found


def fields(text: str) -> list[tuple[str, str, str]]:
    return sorted(
        (name, spec or "", conv or "")
        for _, name, spec, conv in string.Formatter().parse(text)
        if name is not None
    )


@pytest.fixture
def language():
    before = i18n.language()
    yield i18n.set_language
    i18n.set_language(before)


@pytest.mark.parametrize("code", [c for c in i18n.LANGUAGES if c != i18n.SOURCE_LANGUAGE])
def test_catalog_has_every_text_and_nothing_else(code):
    texts, catalog = source_texts(), i18n.catalog(code)
    missing = {k: where for k, where in texts.items() if k not in catalog}
    unused = sorted(set(catalog) - set(texts))
    assert not missing, f"{len(missing)} texts without a {code} translation: {missing}"
    assert not unused, f"{len(unused)} {code} entries no longer used in the code: {unused}"


@pytest.mark.parametrize("code", [c for c in i18n.LANGUAGES if c != i18n.SOURCE_LANGUAGE])
def test_translations_keep_the_fields_and_the_edge_spaces(code):
    for key, value in i18n.catalog(code).items():
        assert value.strip(), key
        assert fields(value) == fields(key), f"{key!r} -> {value!r}"
        assert key[:1].isspace() == value[:1].isspace(), key
        assert key[-1:].isspace() == value[-1:].isspace(), key


def test_spanish_is_the_source_and_values_fill_the_fields(language):
    language("es")
    assert i18n.t("Revocar") == "Revocar"
    assert i18n.t("Motivo: {reason}", reason="x") == "Motivo: x"
    language("en")
    assert i18n.t("Revocar") == "Revoke"
    assert i18n.t("Motivo: {reason}", reason="x") == "Reason: x"
    assert i18n.t("texto sin traducir") == "texto sin traducir"  # falls back to the source
    assert i18n.N_("HISTÓRICA") == "HISTÓRICA"  # marked, never translated in place


@pytest.mark.parametrize(
    ("forced", "system", "expected"),
    [
        ("en", ["es-ES"], "en"),
        ("", ["es-ES"], "es"),
        ("", ["ca-ES"], "es"),
        ("", ["eu"], "es"),
        ("", ["en-GB", "es-ES"], "en"),
        ("", ["fr-FR"], "en"),
        ("", [], "es"),
        ("de", ["fr_FR.UTF-8"], "en"),
    ],
)
def test_language_comes_from_the_variable_or_the_system(monkeypatch, forced, system, expected):
    monkeypatch.setenv(i18n.LANG_ENV, forced)
    monkeypatch.setattr(i18n, "system_languages", lambda: system)
    assert i18n.detect_language() == expected


def test_unsupported_language_is_refused(language):
    with pytest.raises(ValueError):
        language("fr")


def test_the_app_starts_and_translates_in_english(tmp_path):
    """Imports every interface module in English in a fresh interpreter (module-level texts too)."""
    code = (
        "import safeflight.app, safeflight.ui.fleet_app\n"
        "from safeflight import i18n\n"
        "from safeflight.safety import command_guard\n"
        "assert i18n.language() == 'en'\n"
        "assert i18n.t('SOLO MONITORIZACIÓN · comandos bloqueados') == 'MONITORING ONLY · commands blocked'\n"
        "print('ok')\n"
    )
    env = {
        "SAFEFLIGHT_LANG": "en",
        "SAFEFLIGHT_CONFIG_DIR": str(tmp_path),
        "SAFEFLIGHT_LOG_DIR": str(tmp_path),
    }
    import os

    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith("ok")
