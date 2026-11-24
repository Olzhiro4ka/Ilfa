"""Generate public BIFF8 examples; never reads private inputs.

Run: uv run --no-project --with xlwt==1.3.0 python tests/fixtures/synthetic/generate.py
"""
import hashlib
import json
from pathlib import Path

import xlwt

ROOT = Path(__file__).parent
LABELS = ['№', 'Дата визита', 'Склад', 'Фамилия', 'Имя', 'Пол',
          'Контрагент', 'Автор', 'Комментарий', '', 'Товары и услуги']
HEADERS = ['Наименование', 'Врач', 'Количество', 'Цена', 'Сумма']


def create(filename, number, date, services, comment='Синтетический пример', surname='Тестовый'):
    book = xlwt.Workbook()
    sheet = book.add_sheet('Карточка')
    values = [number, date, '', surname, 'Пациент', 'муж', '', 'Демо сотрудник', comment]
    for row, label in enumerate(LABELS):
        if label:
            sheet.write(row, 0, label)
        if row < len(values) and values[row] != '':
            sheet.write(row, 1, values[row])
    for col, label in enumerate(HEADERS):
        sheet.write(11, col, label)
    for row, service in enumerate(services, 12):
        for col, value in enumerate(service):
            sheet.write(row, col, value)
    book.save(str(ROOT / filename))
    return {
        'visit_number_candidate': str(number), 'visit_date': date[6:]+'-'+date[3:5]+'-'+date[:2],
        'patient': {'surname': 'Тестовый', 'given_name': 'Пациент',
                    'matching_name': 'Тестовый Пациент', 'sex_source': 'муж', 'phone': None},
        'warehouse': None, 'counterparty': None, 'author': 'Демо сотрудник',
        'comment': comment or None,
        'services': [{'name': s[0], 'doctor': s[1], 'quantity': format(s[2], '.2f'),
                      'unit_price': format(s[3], '.2f'), 'amount': format(s[4], '.2f')}
                     for s in services],
        'revenue': format(sum(s[4] for s in services), '.2f'),
    }


def main():
    one = [('Демо консультация', 'Демо врач', 1, 1200, 1200)]
    cases = [
        ('normal.xls', 900001, '10.02.2025', one, 'Синтетический пример'),
        ('multiple_services.xls', 900002, '11.02.2025',
         one + [('Демо процедура', 'Демо врач', 1, 800, 720)], 'Синтетический пример'),
        ('empty_optional.xls', 900003, '12.02.2025', one, ''),
        ('late_visit.xls', 900004, '05.01.2025', one, 'Синтетический пример'),
    ]
    expected = {'status': 'preliminary', 'schema': 'A01-layout-v1', 'files': {}}
    for filename, number, date, services, comment in cases:
        expected['files'][filename] = {'expected': create(filename, number, date, services, comment)}
    (ROOT / 'exact_duplicate.xls').write_bytes((ROOT / 'normal.xls').read_bytes())
    expected['files']['exact_duplicate.xls'] = {'duplicate_of': 'normal.xls',
                                               'expected': expected['files']['normal.xls']['expected']}
    (ROOT / 'corrupted.xls').write_bytes(bytes.fromhex('d0cf11e0a1b11ae1') + b'broken synthetic OLE')
    expected['files']['corrupted.xls'] = {'error': 'XLS_CORRUPT'}
    for filename, case in expected['files'].items():
        case['sha256'] = hashlib.sha256((ROOT / filename).read_bytes()).hexdigest()
    (ROOT / 'expected.json').write_text(json.dumps(expected, ensure_ascii=False, indent=2)+'\n')


if __name__ == '__main__':
    main()
