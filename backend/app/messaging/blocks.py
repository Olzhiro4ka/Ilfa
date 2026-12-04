"""Versioned administrative copy selected from confirmed invitation facts."""

from dataclasses import dataclass
from hashlib import sha256

OCCASION = "LAPSED_AFTER_FIRST_VISIT"
INVITATION_TEMPLATE_VERSION = 6


@dataclass(frozen=True)
class Block:
    id: str
    text: str
    version: int = 1

    alternatives: tuple[str, ...] = ()

    def select(self, key):
        index = variant_index(key, 1 + len(self.alternatives))
        if index == 0:
            return self
        return Block(f"{self.id}-{index + 1}", self.alternatives[index - 1], self.version)

    @property
    def reference(self):
        return f"{self.id}@{self.version}"


def variant_index(key, count):
    if not key:
        return 0
    return int.from_bytes(sha256(str(key).encode()).digest()[:8], "big") % count


GREETING = Block("greeting-general", "Здравствуйте!")
NAMED_GREETING = Block("greeting-name", "Здравствуйте, {name}!")
SIGNATURE = Block("clinic-signature", "Команда клиники «Ильфа»", version=2)
FIRST_VISIT = Block(
    "first-visit-follow-up",
    "Рады, что вы выбрали нашу клинику! Если потом вспомнили, о чём ещё хотели спросить, можете написать нам здесь.",
    5,
    (
        "Спасибо, что приходили к нам. Бывает, уже дома вспоминаешь, о чём хотел спросить на первом приёме. Если у вас остался такой вопрос, можете задать его нам здесь.",
        "Надеемся, первый визит оставил у вас хорошее впечатление. Хотели узнать, всё ли вам было понятно после первого визита. Если хочется что-то уточнить, можете просто ответить на это сообщение.",
    ),
)


def greeting(given_name):
    name = " ".join((given_name or "").split())
    block = NAMED_GREETING if 0 < len(name) <= 80 else GREETING
    return block, block.text.format(name=name)


def invitation(given_name="", *, key=None):
    body = FIRST_VISIT.select(key)
    block, salutation = greeting(given_name)
    return {
        "blocks": [item.reference for item in (block, body, SIGNATURE)],
        "text": "\n\n".join((salutation, body.text, SIGNATURE.text)),
        "reason": "Подтверждён повод A05. Предлагаем помощь после визита.",
    }
