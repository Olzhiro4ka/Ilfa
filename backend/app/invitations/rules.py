"""Deterministic demo rules and administrative block catalog."""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from app.messaging.blocks import SIGNATURE, Block, greeting

Kind = Literal["control", "maintenance", "exam", "hygiene", "general"]
DEMO_HYGIENE_SERVICE = "Профессиональная гигиена полости рта"
DEMO_INTERVAL = timedelta(days=180)
CONTACT_INTERVAL = timedelta(days=30)
CHANNEL = "demo"

CONSENT_MISSING = "Согласие на сообщения отсутствует"
CONSENT_REVOKED = "Согласие на сообщения отозвано"
BOOKING_MATCH = "Есть подходящая подтверждённая запись"
RECENT_CONTACT = "С последнего принятого приглашения прошло меньше 30 календарных дней"
OUTDATED = "Повод утратил актуальность"
CHANGED = "Данные приглашения изменились"
QUEUE_FAILED = "Воркер не завершил задание отправки"


@dataclass(frozen=True)
class Rule:
    id: str
    label: str
    body: Block
    version: int = 1


RULES: dict[Kind, Rule] = {
    "control": Rule(
        "assigned-control", "Контроль по назначению",
        Block("assigned-control-invite", "Врач рекомендовал вам контрольный визит. Подобрать время для записи?", 3),
    ),
    "maintenance": Rule(
        "assigned-maintenance", "Поддерживающий визит",
        Block("assigned-maintenance-invite", "По вашему плану пора записаться на поддерживающий приём. В какой день вам удобнее прийти?", 3),
    ),
    "exam": Rule(
        "assigned-exam", "Плановый осмотр",
        Block("assigned-exam-invite", "По вашему плану подошло время осмотра. Хотите выбрать день?", 3),
    ),
    "hygiene": Rule(
        "hygiene", "Профгигиена",
        Block("hygiene-invite", "Вы были у нас на профессиональной чистке. Хотите записаться снова?", 3),
    ),
    "general": Rule(
        "last-visit", "Общий контакт по последнему визиту",
        Block("last-visit-invite", "Остались ли у вас вопросы после приёма? Можете написать нам сюда.", 3),
    ),
}
PLANNED_HYGIENE = Block(
    "planned-hygiene-invite", "По вашему плану подошло время профессиональной чистки. Подобрать день?", 2,
)


PAST_PLAN = {
    "control": Block("past-control", "Врач рекомендовал вам прийти на контроль. Вам ещё нужна помощь с записью?"),
    "maintenance": Block("past-maintenance", "В вашем плане был поддерживающий приём. Хотите подобрать новую дату?"),
    "exam": Block("past-exam", "Мы планировали пригласить вас на осмотр. Удобно сейчас выбрать день?"),
    "hygiene": Block("past-hygiene", "По вашему плану мы хотели напомнить о профессиональной чистке. Вам ещё актуальна запись?"),
}


@dataclass(frozen=True)
class Candidate:
    kind: Kind
    source: str
    fact_date: date
    due_date: date
    fact_id: str

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.fact_id}:{self.fact_date}"

    def public(self) -> dict:
        rule = RULES[self.kind]
        return {
            "rule_id": rule.id,
            "rule_version": rule.version,
            "label": rule.label,
            "source": self.source,
            "fact_date": self.fact_date.isoformat(),
            "due_date": self.due_date.isoformat(),
        }


PLAN_SOURCES = {
    "control": "Назначение стоматолога (демо)",
    "maintenance": "Индивидуальный пародонтологический план (демо)",
    "exam": "Индивидуальный план осмотров (демо)",
    "hygiene": "Индивидуальный план профгигиены (демо)",
}


@dataclass(frozen=True)
class Facts:
    today: date
    last_visit: tuple[str, date] | None
    last_hygiene: tuple[str, date] | None
    plans: dict[Kind, date]
    consent: Literal["granted", "revoked", "missing"]
    booked_kinds: frozenset[Kind]
    booking_known: bool
    last_accepted: date | None
    consumed: frozenset[str]


def candidates_for(facts: Facts) -> list[Candidate]:
    candidates = []
    for kind in RULES:
        if kind in facts.plans:
            due = facts.plans[kind]
            candidates.append(Candidate(kind, PLAN_SOURCES[kind], due, due, "plan"))
    if facts.last_hygiene and "hygiene" not in facts.plans:
        visit_id, visit_date = facts.last_hygiene
        candidates.append(Candidate(
            "hygiene", "Подтверждённая услуга из демо-справочника",
            visit_date, visit_date + DEMO_INTERVAL, visit_id,
        ))
    if facts.last_visit:
        visit_id, visit_date = facts.last_visit
        candidates.append(Candidate(
            "general", "Последний состоявшийся визит",
            visit_date, visit_date + DEMO_INTERVAL, visit_id,
        ))
    return candidates


def due_candidates(facts: Facts) -> list[Candidate]:
    return [candidate for candidate in candidates_for(facts)
            if candidate.due_date <= facts.today and candidate.key not in facts.consumed]


def choose(facts: Facts) -> tuple[list[Candidate], str | None]:
    due = due_candidates(facts)
    if facts.consent != "granted":
        return [], CONSENT_MISSING if facts.consent == "missing" else CONSENT_REVOKED
    available = [candidate for candidate in due if candidate.kind not in facts.booked_kinds]
    if not available:
        return [], BOOKING_MATCH if due else OUTDATED
    if facts.last_accepted and facts.today - facts.last_accepted < CONTACT_INTERVAL:
        return (available if available[0].kind == "control" else []), RECENT_CONTACT
    return available, None


def render(kind: Kind, given_name="", *, planned=False, past_plan=False) -> dict:
    salutation, first_line = greeting(given_name)
    if planned and past_plan and kind in PAST_PLAN:
        body = PAST_PLAN[kind]
    elif kind == "hygiene":
        body = PLANNED_HYGIENE if planned else RULES[kind].body
    else:
        body = RULES[kind].body
    blocks = (salutation, body, SIGNATURE)
    return {
        "text": "\n\n".join((first_line, *(block.text for block in blocks[1:]))),
        "blocks": [{"id": block.id, "version": block.version} for block in blocks],
        "channel": CHANNEL,
    }
