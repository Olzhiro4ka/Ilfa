from pathlib import Path
from string import Formatter

import yaml

SLOTS = {"clinic": "клиника «Ильфа»"}
TEMPLATE_PATH = Path(__file__).with_name("templates") / "lapsed-first-visit.v1.yaml"


def render(template: dict) -> str:
    allowed = set(template["allowed_slots"])
    if not allowed <= SLOTS.keys():
        raise ValueError("Unknown allowed slot")
    for _, field, spec, conversion in Formatter().parse(template["text"]):
        if field is not None and (field not in allowed or spec or conversion):
            raise ValueError("Invalid template slot")
    return template["text"].format_map(SLOTS)


def active_template() -> dict:
    template = yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8"))
    return {**template, "rendered_text": render(template)}
