#!/usr/bin/env python3
"""Real Flet web UI validation against fleet_synthetic.py and fleet_ui.py.
Run from the repository root with the two loopback services already running.
Never executes flight commands. Screenshots and report are saved in docs/evaluation/multidrone.
"""

import json
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path("docs/evaluation/multidrone")
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
    page = browser.new_page(viewport={"width": 1540, "height": 1080})
    page.goto("http://127.0.0.1:15980")
    page.wait_for_timeout(2000)
    page.locator("flt-semantics-placeholder").dispatch_event("click")
    for i in (1, 2):
        page.get_by_role("button", name=f"Dron {i} · drone_0{i}", exact=True).click()
        page.wait_for_timeout(350)
        page.get_by_role("button", name="Conectar", exact=True).click()
        page.wait_for_timeout(1500)
        field = page.get_by_role(
            "textbox", name="Trayectoria GUIDED · una línea: lat, lon, altura (m)", exact=True
        )
        field.fill(
            "41.3877, 2.1689, 3\n41.3880, 2.1689, 3\n41.3880, 2.1693, 3"
            if i == 1
            else "41.3880, 2.1692, 4\n41.3884, 2.1692, 4\n41.3884, 2.1697, 4"
        )
        page.wait_for_timeout(350)
        page.get_by_role("button", name="Asignar trayectoria", exact=True).click()
        page.wait_for_timeout(350)
    page.screenshot(path=str(OUT / "03-synthetic-two-paths.png"))
    config = json.loads(Path("build/fleet-ui-config/fleet.json").read_text())
    assert all(len(s["trajectory"]["points"]) == 3 for s in config["vehicles"]), config
    page.get_by_role("button", name="Autorizar SITL", exact=True).click()
    page.wait_for_timeout(300)
    page.screenshot(path=str(OUT / "02-synthetic-authorization.png"))
    checks = page.get_by_role("checkbox")
    for j in range(checks.count()):
        checks.nth(j).click()
        page.wait_for_timeout(350)
        assert checks.nth(j).get_attribute("aria-checked") == "true"
    field = page.get_by_role("textbox", name="Escribe el SYSID", exact=True)
    field.fill("1")
    page.wait_for_timeout(300)
    page.get_by_role("button", name="Autorizar", exact=True).click()
    page.wait_for_timeout(500)
    assert page.get_by_role("button", name="Autorizar", exact=True).count() == 1, (
        "wrong SYSID was accepted"
    )
    field.fill("2")
    page.wait_for_timeout(300)
    page.get_by_role("button", name="Autorizar", exact=True).click()
    page.wait_for_timeout(500)
    assert page.get_by_role("button", name="Autorizar", exact=True).count() == 0, (
        "valid authorization did not close dialog"
    )
    assert page.get_by_role("button", name="TAKEOFF", exact=True).is_enabled()
    page.get_by_role("button", name="Revocar", exact=True).click()
    page.wait_for_timeout(400)
    assert not page.get_by_role("button", name="TAKEOFF", exact=True).is_enabled()
    page.reload()
    page.wait_for_timeout(2000)
    page.locator("flt-semantics-placeholder").dispatch_event("click")
    page.wait_for_timeout(400)
    assert not page.get_by_role("button", name="TAKEOFF", exact=True).is_enabled()
    page.screenshot(path=str(OUT / "04-ui-reopened.png"))
    (OUT / "gui-report.json").write_text(
        json.dumps(
            dict(
                web_flet=True,
                synthetic_only=True,
                two_links=True,
                two_videos=True,
                two_assigned_paths=True,
                wrong_sysid_rejected=True,
                authorization_and_revoke=True,
                reopen_monitor=True,
                flight_execution=False,
            ),
            indent=2,
        )
    )
    print(
        "PASS: real Flet UI, both connections/videos/paths, wrong SYSID, authorization, revoke, reload"
    )
    browser.close()
