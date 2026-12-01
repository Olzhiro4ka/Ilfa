"""Versioned administrative copy selected from confirmed invitation facts."""

from dataclasses import dataclass

OCCASION = "LAPSED_AFTER_FIRST_VISIT"
INVITATION_TEMPLATE_VERSION = 2


@dataclass(frozen=True)
class Block:
    id: str
    text: str
    version: int = 1

    @property
    def reference(self):
        return f"{self.id}@{self.version}"


GREETING = Block("greeting-general", "Здравствуйте!")
NAMED_GREETING = Block("greeting-name", "Здравствуйте, {name}!")
SIGNATURE = Block("clinic-signature", "Команда клиники «Ильфа»", version=2)
FIRST_VISIT = Block(
    "first-visit-follow-up",
    "Если после вашего визита остались вопросы или нужна помощь с записью, мы на связи.",
)
CONTACT = Block(
    "invitation-contact",
    "Если вам удобно, поможем подобрать время.",
    version=2,
)


def greeting(given_name):
    name = " ".join((given_name or "").split())
    block = NAMED_GREETING if 0 < len(name) <= 80 else GREETING
    return block, block.text.format(name=name)


def invitation(given_name=""):
    block, salutation = greeting(given_name)
    return {
        "blocks": [item.reference for item in (block, FIRST_VISIT, SIGNATURE)],
        "text": "\n\n".join((salutation, FIRST_VISIT.text, SIGNATURE.text)),
        "reason": "Подтверждён повод A05. Предлагаем помощь после визита.",
    }
