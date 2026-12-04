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
        Block(
            "assigned-control-invite",
            "Будем рады видеть вас снова. Врач рекомендовал вам прийти на контроль. Если будете планировать неделю, в какой день вам удобнее заглянуть?",
            5,
            (
                "Пишем про контрольный визит, который рекомендовал врач. Если хотите, пришлём несколько вариантов времени сюда.",
                "Подошло время контроля, который вам рекомендовал врач. Вам проще прийти с утра или ближе к вечеру?",
            ),
        ),
    ),
    "maintenance": Rule(
        "assigned-maintenance", "Поддерживающий визит",
        Block(
            "assigned-maintenance-invite",
            "По вашему плану подошло время поддерживающего приёма. В какой день вам было бы удобно?",
            5,
            (
                "Будем рады подобрать время, которое вам подойдёт. Пишем про следующий поддерживающий приём. Если уже знаете своё расписание, подскажите, когда вам удобно заглянуть.",
                "В вашем плане сейчас стоит поддерживающий визит. Прислать вам свободные часы на выбор?",
            ),
        ),
    ),
    "exam": Rule(
        "assigned-exam", "Плановый осмотр",
        Block(
            "assigned-exam-invite",
            "Подошло время осмотра, который врач наметил в вашем плане. Удобно будет обсудить запись здесь?",
            5,
            (
                "Пишем по поводу планового осмотра. Если хотите выбрать день, подскажите, когда вам проще прийти.",
                "В вашем плане на это время намечен осмотр. Посмотреть для вас ближайшие даты или вернуться к этому позже?",
            ),
        ),
    ),
    "hygiene": Rule(
        "hygiene", "Профгигиена",
        Block(
            "hygiene-invite",
            "Вы были у нас на профессиональной чистке. Если думаете прийти ещё раз, можно договориться о дне прямо здесь.",
            5,
            (
                "Будем рады видеть вас на следующей чистке. Вы приходили к нам на профессиональную чистку. Хотели узнать, планируете ли ещё одну. Если да, прислать свободные часы?",
                "Пишем по поводу профессиональной чистки. Если вы уже думали о следующей, подскажите, какие дни вам подходят.",
            ),
        ),
    ),
    "general": Rule(
        "last-visit", "Общий контакт по последнему визиту",
        Block(
            "last-visit-invite",
            "Спасибо, что выбрали нашу клинику! Иногда вопрос приходит в голову уже дома. Если так вышло, можете задать его здесь.",
            6,
            (
                "Надеемся, вам было комфортно у нас на приёме. Если после приёма хочется что-то уточнить, можете просто написать нам, что осталось непонятным.",
                "Если захотите вернуться к разговору с приёма, можете ответить на это сообщение. Будем рады вас услышать.",
            ),
        ),
    ),
}
PLANNED_HYGIENE = Block(
    "planned-hygiene-invite",
    "Будем рады снова вас увидеть. По вашему плану сейчас время для профессиональной чистки. Когда вам было бы удобно прийти?",
    4,
    (
        "Пишем про следующую чистку, которую врач отметил в вашем плане. Прислать несколько дат?",
        "Подошёл срок плановой чистки. Если хотите записаться, подскажите, в какие дни вам легче выбраться.",
    ),
)


PAST_PLAN = {
    "control": Block(
        "past-control",
        "Если планы поменялись, поможем найти другое время. Возвращаемся к контрольному визиту, который рекомендовал врач. Получилось его запланировать или ещё подобрать время?",
        3,
        (
            "Врач рекомендовал вам прийти на контроль. Если вопрос с записью ещё открыт, в какой день вам удобно?",
            "Мы собирались связаться с вами по поводу контроля. Удобно сейчас выбрать день или лучше вернуться к этому позже?",
        ),
    ),
    "maintenance": Block(
        "past-maintenance",
        "Если вам удобнее, можем подобрать время в переписке. Хотели вернуться к поддерживающему приёму из вашего плана. Если он ещё впереди, когда вам было бы удобно прийти?",
        3,
        (
            "По плану уже подошло время поддерживающего визита. Вы уже решили, когда пойдёте, или прислать варианты?",
            "Пишем про поддерживающий приём. Если отложили его на потом, можем сейчас посмотреть даты вместе.",
        ),
    ),
    "exam": Block(
        "past-exam",
        "Пишем про осмотр, который был намечен в вашем плане. Вы уже успели его пройти или ещё выбираете день?",
        3,
        (
            "Будем рады помочь с записью. Хотели вернуться к вопросу о плановом осмотре. Удобно выбрать дату сейчас или пока отложим?",
            "Если вопрос с плановым осмотром ещё открыт, подскажите, когда вам удобнее прийти. Посмотрим свободные часы.",
        ),
    ),
    "hygiene": Block(
        "past-hygiene",
        "В вашем плане была профессиональная чистка. Вы уже успели её сделать или ещё подбираете время?",
        3,
        (
            "Если нужно, подберём время вместе. Возвращаемся к плановой чистке. Если всё ещё собираетесь к нам, в какие дни вам удобно?",
            "У вас в плане была чистка. Прислать ближайшие свободные даты или пока отложим?",
        ),
    ),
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
    available = [candidate for candidate in due if candidate.kind not in facts.booked_kinds]
    if not available:
        return [], BOOKING_MATCH if due else OUTDATED
    if facts.last_accepted and facts.today - facts.last_accepted < CONTACT_INTERVAL:
        return (available if available[0].kind == "control" else []), RECENT_CONTACT
    return available, None


def render(kind: Kind, given_name="", *, planned=False, past_plan=False, key=None) -> dict:
    salutation, first_line = greeting(given_name)
    if planned and past_plan and kind in PAST_PLAN:
        body = PAST_PLAN[kind]
    elif kind == "hygiene":
        body = PLANNED_HYGIENE if planned else RULES[kind].body
    else:
        body = RULES[kind].body
    blocks = (salutation, body.select(key), SIGNATURE)
    return {
        "text": "\n\n".join((first_line, *(block.text for block in blocks[1:]))),
        "blocks": [{"id": block.id, "version": block.version} for block in blocks],
        "channel": CHANNEL,
    }
