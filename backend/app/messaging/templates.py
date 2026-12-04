from pathlib import Path
from string import Formatter

import yaml

from .blocks import variant_index

SLOTS = {"clinic": "стоматологическая клиника «Ильфа»", "greeting": "Здравствуйте!"}
TEMPLATE_PATH = Path(__file__).with_name("templates") / "lapsed-first-visit.v6.yaml"


def render(template: dict, given_name: str = "") -> str:
    allowed = set(template["allowed_slots"])
    if not allowed <= SLOTS.keys():
        raise ValueError("Unknown allowed slot")
    for _, field, spec, conversion in Formatter().parse(template["text"]):
        if field is not None and (field not in allowed or spec or conversion):
            raise ValueError("Invalid template slot")
    name = " ".join(given_name.split())
    slots = {**SLOTS, "greeting": f"Здравствуйте, {name}!" if name else SLOTS["greeting"]}
    return template["text"].format_map(slots)


def active_template(key=None) -> dict:
    template = yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8"))
    texts = template.pop("texts")
    template["text"] = texts[variant_index(key, len(texts))]
    return {**template, "rendered_text": render(template, "Анна")}
