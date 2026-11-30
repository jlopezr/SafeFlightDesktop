"""Loaded by pytest before any other conftest: the tests check the Spanish source
texts, so they run in Spanish whatever the system language (safeflight.i18n)."""

import os

os.environ["SAFEFLIGHT_LANG"] = "es"
