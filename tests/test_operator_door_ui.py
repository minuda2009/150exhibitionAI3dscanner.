"""Static contract checks for the Operator door status and demo toggle."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "frontend" / "operator" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "frontend" / "operator" / "operator.js").read_text(encoding="utf-8")


def test_operator_door_banner_text_is_exact() -> None:
    assert (
        "Door open. Scan paused. Close the door, check nobody moved the plate, then press Resume."
        in HTML
    )


def test_operator_has_door_status_and_demo_toggle() -> None:
    for element_id in ("healthDoor", "doorBanner", "demoDoorToggle", "demoDoorRow"):
        assert f'id="{element_id}"' in HTML


def test_operator_door_toggle_uses_demo_endpoint() -> None:
    assert "door_open=${e.target.checked}" in JS
    assert 'updateDoorState(h.door_open' in JS
