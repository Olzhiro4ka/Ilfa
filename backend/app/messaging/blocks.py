"""Administrative draft blocks for the existing A05 occasion."""

from dataclasses import dataclass
from functools import lru_cache
from itertools import product
from os import getenv
from pathlib import Path
from string import Formatter

from .templates import SLOTS

OCCASION = "LAPSED_AFTER_FIRST_VISIT"
CHANNEL = "demo"
LIMIT = 480
ROLES = ("greeting", "body", "action", "wish", "signature")
MODEL = Path(getenv("ILFA_INVITATION_MODEL",
                   str(Path(__file__).resolve().parents[3] / ".ml-pilots/invitations/model.json")))


@dataclass(frozen=True)
class Block:
    id: str
    role: str
    text: str
    fields: tuple[str, ...] = ()
    version: int = 1
    occasions: tuple[str, ...] = (OCCASION,)
    channels: tuple[str, ...] = (CHANNEL,)
    enabled: bool = False

    @property
    def reference(self):
        return f"{self.id}@{self.version}"


# Initial variants are restricted to drafts for manual approval in the demo workflow.
CATALOG = (
    Block("greeting-general", "greeting", "Здравствуйте!", enabled=True),
    Block("greeting-name", "greeting", "Здравствуйте, {name}!", ("name",), enabled=True),
    Block("return-short", "body", "Приглашаем вас на повторный приём.", enabled=True),
    Block("return-clinic", "body", "Приглашаем вас на повторный приём в клинику «Ильфа».",
          enabled=True),
    Block("call-booking", "action", "Для записи свяжитесь с регистратурой.", enabled=True),
    Block("call-details", "action", "Если хотите узнать подробнее, свяжитесь с регистратурой.",
          enabled=True),
    Block("wish-day", "wish", "Хорошего дня!", enabled=True),
    Block("clinic-signature", "signature", "Администрация клиники «Ильфа».", enabled=True),
)


def options(*, occasion, channel, consent, name="", address="general", booking=None):
    if not consent or booking is True:
        return []
    name = " ".join(name.split())
    slots = {"name": name if address == "name" else "", "clinic": SLOTS["clinic"]}
    groups = {role: [] for role in ROLES}
    for block in CATALOG:
        if not block.enabled or occasion not in block.occasions or channel not in block.channels:
            continue
        placeholders = {key for _, key, _, _ in Formatter().parse(block.text) if key is not None}
        if placeholders != set(block.fields) or not all(slots.get(key) for key in block.fields):
            continue
        groups[block.role].append(block)

    choices = []
    for blocks in product(*(groups[role] + ([None] if role == "wish" else []) for role in ROLES)):
        greeting, body, action, wish, _ = blocks
        if booking is None and action.id == "call-booking":
            continue
        if wish and body.id == "return-clinic" and action.id == "call-details":
            continue
        selected = tuple(block for block in blocks if block is not None)
        text = "\n\n".join(block.text.format_map(slots) for block in selected)
        if len(text) > LIMIT:
            continue
        choices.append({
            "blocks": [block.reference for block in selected],
            "text": text,
            "features": [
                float(address == "name"), float(booking is False),
                float(greeting.id == "greeting-name"), float(body.id == "return-clinic"),
                float(action.id == "call-booking"), float(wish is not None),
                float(booking is False and action.id == "call-booking"),
                float(address == "name" and wish is not None),
            ],
        })
    return choices


def score(model, choice):
    from math import exp

    logit = model["intercept"] + sum(
        weight * value for weight, value in zip(model["weights"], choice["features"], strict=True)
    )
    return 1 / (1 + exp(-logit))


@lru_cache(maxsize=1)
def load_ranker():
    import json

    return json.loads(MODEL.read_text(encoding="utf-8"))


def draft(**facts):
    choices = options(**facts)
    if not choices:
        return None
    try:
        model = load_ranker()
    except FileNotFoundError:
        model = None
    if model is None:
        choice = next((item for item in choices if "greeting-name@1" in item["blocks"]), choices[0])
    else:
        choice = max(choices, key=lambda option: score(model, option))
    if model is not None and score(model, choice) < model["threshold"]:
        return None
    reason = "Подтверждён повод A05. Текст предлагает связаться с регистратурой."
    if facts.get("booking") is None:
        reason += " Сведения о записи отсутствуют."
    if "greeting-name@1" in choice["blocks"]:
        reason += " Использовано именное приветствие по правилам A05."
    if model is None:
        reason += " Использован фиксированный приоритет блоков."
    return {key: choice[key] for key in ("text", "blocks")} | {"reason": reason}


def invitation(given_name=""):
    return draft(occasion=OCCASION, channel=CHANNEL, consent=True,
                 address="name" if given_name else "general", name=given_name)
