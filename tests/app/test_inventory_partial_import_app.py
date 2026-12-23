"""App-level guard: a partial inventory import is rejected and reported, not applied."""
from __future__ import annotations

import json

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.inventory.normalizer import FULL_INVENTORY_SECTIONS

KUVA = "/Lotus/Types/Items/MiscItems/Kuva"


def _full_payload(kuva: int) -> dict:
    payload = {section: [] for section in FULL_INVENTORY_SECTIONS}
    payload["MiscItems"] = [{"ItemType": KUVA, "ItemCount": kuva}]
    return payload


def test_partial_inventory_file_import_is_reported_without_replacing_state(
    temp_data_dir, tmp_path, qapp
):
    app = HavvFrameApp(AppConfig(), create_overlay=False)
    try:
        app._apply_inventory(_full_payload(5), "test")
        assert app.snapshot.stacks[KUVA] == 5
        summary_before = app.inventory.summary()
        ledger_before = app.ledger.state()
        assert app.ledger.stats()["events"] == 0

        errors: list[str] = []
        app.error.connect(errors.append)
        path = tmp_path / "partial.json"
        path.write_text(
            json.dumps({"MiscItems": [{"ItemType": KUVA, "ItemCount": 1}]}),
            encoding="utf-8",
        )
        app.import_inventory_file(path)

        assert errors, "partial import must be reported to the user"
        assert "Инвентарь не обновлён" in errors[0]
        assert "incomplete" in errors[0]
        assert app.inventory.summary() == summary_before
        assert app.ledger.state() == ledger_before
        assert app.ledger.stats()["events"] == 0
        assert app.snapshot.stacks[KUVA] == 5
    finally:
        app.shutdown()
