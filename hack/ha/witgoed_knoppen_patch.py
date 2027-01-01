#!/usr/bin/env python3
"""Add Slim and Spoed to the kitchen dishwasher stack.

Save the current lovelace/config for url_path dashboard-keuken as IN.json.
Run python3 hack/ha/witgoed_knoppen_patch.py IN.json OUT.json, then send
OUT.json as config with lovelace/config/save for url_path dashboard-keuken.
To roll back, save the old config again.
"""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys


SLIM = "input_button.vaatwasser_slim"
STAND = "input_select.vaatwasser_slim_stand"


def walk(value):
    """Include cards inside custom wrappers such as tabs as well as ordinary stacks."""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def cards(parent):
    children = parent.get("cards")
    if not isinstance(children, list):
        return []
    return [child for child in children if isinstance(child, dict)]


def dishwasher_stacks(view):
    for stack in walk(cards(view)):
        if stack.get("type") != "custom:vertical-stack-in-card":
            continue
        for grid in cards(stack):
            if grid.get("type") != "grid":
                continue
            tiles = cards(grid)
            status = next((t for t in tiles if t.get("entity") == "sensor.vaatwasser_status"), None)
            if status is None:
                continue
            style = status.get("card_mod")
            if style is None:
                style = next((t["card_mod"] for t in tiles if t.get("card_mod") is not None), None)
            yield stack, style
            break  # Count each stack once, even if it has several matching grids.


def button(label, icon, entity, description, style):
    tile = {
        "type": "custom:mushroom-template-card",
        "primary": label,
        "secondary": "{{ 'Alleen advies' if is_state('%s', 'advies') else '%s' }}" % (STAND, description),
        "icon": icon,
        "entity": entity,
        "layout": "vertical",
        "tap_action": {
            "action": "perform-action",
            "perform_action": "input_button.press",
            "target": {"entity_id": entity},
        },
        "hold_action": {"action": "none"},
        "double_tap_action": {"action": "none"},
    }
    if style is not None:
        tile["card_mod"] = deepcopy(style)
    return tile


def controls(style):
    grid = {
        "type": "grid",
        "columns": 2,
        "square": False,
        "cards": [
            button("Slim", "mdi:leaf", SLIM, "Goedkoopste tijd", style),
            button("Spoed", "mdi:flash", "input_button.vaatwasser_spoed", "Zo snel mogelijk", style),
        ],
    }
    status = {
        "type": "markdown",
        "content": (
            "{% set status = states('input_text.vaatwasser_slim_status') %}"
            "{{ '' if status in ['unknown', 'unavailable', ''] else status }}"
        ),
        "card_mod": {
            "style": (
                "ha-card { background: transparent; box-shadow: none; "
                "padding: 0 4px !important; } "
                "ha-markdown { padding: 2px 8px !important; } "
                "p { margin: 0; font-size: 11px; color: var(--secondary-text-color); }"
            ),
        },
    }
    return {
        "type": "conditional",
        "conditions": [{"condition": "state", "entity": STAND, "state": ["advies", "live"]}],
        "card": {"type": "vertical-stack", "cards": [grid, status]},
    }


def patch(config):
    """Return a deep copy with controls in the unique kitchen dishwasher stack."""
    if not isinstance(config, dict) or not isinstance(config.get("views"), list):
        raise ValueError("expected a dashboard with a views list")
    result = deepcopy(config)
    views = [v for v in result["views"] if isinstance(v, dict) and v.get("path") == "keuken"]
    if len(views) != 1:
        raise ValueError(f"expected one keuken view, found {len(views)}")
    matches = list(dishwasher_stacks(views[0]))
    if len(matches) != 1:
        raise ValueError(f"expected one dishwasher stack in keuken, found {len(matches)}")

    stack, style = matches[0]
    children = stack["cards"]
    for index, child in enumerate(children):
        if not isinstance(child, dict) or child.get("type") != "conditional":
            continue
        if any(item.get("entity") == SLIM or item.get("entity_id") == SLIM for item in walk(child)):
            children[index] = controls(style)
            break
    else:
        children.append(controls(style))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, metavar="IN.json")
    parser.add_argument("destination", type=Path, metavar="OUT.json")
    args = parser.parse_args()
    try:
        data = json.loads(args.source.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "result" in data:
            data = data["result"]
        output = json.dumps(patch(data), ensure_ascii=False, indent=2)
        args.destination.write_text(output + "\n", encoding="utf-8")
    except (ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
