import io
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import xlrd

OLE = bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1")
HEADERS = ("наименование", "врач", "количество", "цена", "сумма")
LABELS = (
    "№",
    "дата визита",
    "фамилия",
    "имя",
    "склад",
    "пол",
    "контрагент",
    "автор",
    "комментарий",
)


class InvalidCard(Exception):
    def __init__(self, code: str, *, review: bool = False):
        super().__init__(code)
        self.code = code
        self.status = "needs_review" if review else "rejected"


@dataclass(frozen=True)
class ServiceLine:
    name: str
    doctor: str
    quantity: Decimal
    unit_price: Decimal
    amount: Decimal


@dataclass(frozen=True)
class Card:
    number: str
    visit_date: date
    surname: str
    given_name: str
    sex: str | None
    warehouse: str | None
    counterparty: str | None
    author: str | None
    comment: str | None
    services: list[ServiceLine]

    @property
    def patient_key(self) -> str:
        return normalize(f"{self.surname} {self.given_name}").casefold()

    @property
    def revenue(self) -> Decimal:
        return sum((line.amount for line in self.services), Decimal("0.00"))


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split())


def label(cell: xlrd.sheet.Cell) -> str:
    return (
        normalize(cell.value).removesuffix(":").rstrip().casefold()
        if (cell.ctype == xlrd.XL_CELL_TEXT)
        else ""
    )


def blank(cell: xlrd.sheet.Cell) -> bool:
    return cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK) or (
        cell.ctype == xlrd.XL_CELL_TEXT and not normalize(cell.value)
    )


def string(cell: xlrd.sheet.Cell, *, required: bool = False) -> str | None:
    if blank(cell) and not required:
        return None
    if cell.ctype != xlrd.XL_CELL_TEXT or blank(cell):
        raise InvalidCard("XLS_REQUIRED_FIELD_MISSING")
    return normalize(cell.value)


def number(cell: xlrd.sheet.Cell, *, scale: int | None = None) -> Decimal:
    if cell.ctype != xlrd.XL_CELL_NUMBER:
        raise InvalidCard("XLS_INVALID_NUMBER")
    value = Decimal(str(cell.value))
    if not value.is_finite() or not 0 <= value < 10**14:
        raise InvalidCard("XLS_INVALID_NUMBER")
    if scale is not None:
        decimal_value = value.quantize(Decimal(1).scaleb(-scale))
        if value != decimal_value:
            raise InvalidCard("XLS_INVALID_NUMBER")
        return decimal_value
    return value


def parse_card(data: bytes, filename_number: str | None = None) -> Card:
    if not data.startswith(OLE):
        raise InvalidCard("XLS_UNSUPPORTED_FORMAT")
    try:
        book = xlrd.open_workbook(file_contents=data, formatting_info=True, logfile=io.StringIO())
    except Exception:
        raise InvalidCard("XLS_CORRUPT") from None
    try:
        if book.biff_version != 80:
            raise InvalidCard("XLS_UNSUPPORTED_FORMAT")
        if book.nsheets != 1:
            raise InvalidCard("XLS_AMBIGUOUS_LAYOUT", review=True)
        return parse_sheet(book.sheet_by_index(0), filename_number)
    finally:
        book.release_resources()


def parse_sheet(sheet: xlrd.sheet.Sheet, filename_number: str | None) -> Card:
    if sheet.merged_cells:
        raise InvalidCard("XLS_AMBIGUOUS_LAYOUT", review=True)
    markers = []
    headers = []
    for row in range(sheet.nrows):
        cells = tuple(map(label, sheet.row(row)))
        markers.extend(row for cell in cells if cell == "товары и услуги")
        headers.extend(
            (row, column)
            for column in range(len(cells) - 4)
            if cells[column : column + 5] == HEADERS
        )
    if len(markers) > 1 or len(headers) > 1:
        raise InvalidCard("XLS_AMBIGUOUS_LAYOUT", review=True)
    if not markers or not headers or headers[0][0] <= markers[0]:
        raise InvalidCard("XLS_LAYOUT_MISMATCH")

    fields = {}
    for row in range(markers[0]):
        for column, cell in enumerate(sheet.row(row)):
            key = label(cell)
            if key in LABELS:
                if key in fields:
                    raise InvalidCard("XLS_AMBIGUOUS_LAYOUT", review=True)
                fields[key] = (
                    sheet.cell(row, column + 1) if column + 1 < sheet.ncols else xlrd.empty_cell
                )
    if not set(LABELS[:4]) <= fields.keys():
        raise InvalidCard("XLS_LAYOUT_MISMATCH")
    candidate = number(fields["№"], scale=0)
    if not candidate:
        raise InvalidCard("XLS_INVALID_NUMBER")
    visit_number = str(candidate)
    if filename_number is not None and filename_number != visit_number:
        raise InvalidCard("XLS_VISIT_NUMBER_MISMATCH", review=True)
    raw_date = string(fields["дата визита"], required=True)
    try:
        if not re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4}", raw_date):
            raise ValueError
        visit_date = datetime.strptime(raw_date, "%d.%m.%Y").date()
    except ValueError:
        raise InvalidCard("XLS_INVALID_DATE") from None

    header, column = headers[0]
    lines = []
    for row in range(header + 1, sheet.nrows):
        cells = sheet.row(row)
        if all(map(blank, cells)):
            continue
        name, doctor, quantity, price, amount = cells[column : column + 5]
        if any(not blank(cell) for cell in cells[:column] + cells[column + 5 :]) or any(
            map(blank, (name, quantity, price, amount))
        ):
            raise InvalidCard("XLS_INVALID_SERVICE_ROW")
        if blank(doctor):
            raise InvalidCard("XLS_MISSING_DOCTOR", review=True)
        count = number(quantity)
        if not count:
            raise InvalidCard("XLS_INVALID_NUMBER")
        lines.append(
            ServiceLine(
                string(name, required=True),
                string(doctor, required=True),
                count,
                number(price, scale=2),
                number(amount, scale=2),
            )
        )
    if not lines:
        raise InvalidCard("XLS_REQUIRED_FIELD_MISSING")

    return Card(
        number=visit_number,
        visit_date=visit_date,
        surname=string(fields["фамилия"], required=True),
        given_name=string(fields["имя"], required=True),
        sex=string(fields.get("пол", xlrd.empty_cell)),
        warehouse=string(fields.get("склад", xlrd.empty_cell)),
        counterparty=string(fields.get("контрагент", xlrd.empty_cell)),
        author=string(fields.get("автор", xlrd.empty_cell)),
        comment=string(fields.get("комментарий", xlrd.empty_cell)),
        services=lines,
    )
