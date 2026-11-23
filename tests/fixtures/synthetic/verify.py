"""Read public fixtures with xlrd; compare independently to expected values."""
import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import xlrd

ROOT = Path(__file__).parent


def money(value):
    decimal = Decimal(str(value))
    assert decimal == decimal.quantize(Decimal('0.01'))
    return format(decimal, '.2f')


def main():
    manifest = json.loads((ROOT / 'expected.json').read_text())
    for filename, case in manifest['files'].items():
        data = (ROOT / filename).read_bytes()
        assert hashlib.sha256(data).hexdigest() == case['sha256']
        assert data[:8] == bytes.fromhex('d0cf11e0a1b11ae1')
        if 'error' in case:
            try:
                xlrd.open_workbook(file_contents=data)
            except (xlrd.XLRDError, xlrd.compdoc.CompDocError, EOFError, OSError):
                continue
            raise AssertionError('Corrupted fixture unexpectedly readable')
        book = xlrd.open_workbook(file_contents=data, formatting_info=True)
        assert book.biff_version == 80 and book.nsheets == 1
        sheet = book.sheet_by_index(0)
        assert not sheet.merged_cells and sheet.ncols == 5
        assert sheet.row_values(11) == ['Наименование', 'Врач', 'Количество', 'Цена', 'Сумма']
        assert all(sheet.cell_value(9, c) == '' for c in range(5))
        expected = case['expected']
        assert str(int(sheet.cell_value(0, 1))) == expected['visit_number_candidate']
        assert sheet.cell_type(1, 1) == xlrd.XL_CELL_TEXT
        assert datetime.strptime(sheet.cell_value(1, 1), '%d.%m.%Y').date().isoformat() == expected['visit_date']
        patient = expected['patient']
        for row, key in [(3, 'surname'), (4, 'given_name'), (5, 'sex_source')]:
            assert sheet.cell_value(row, 1) == patient[key]
        assert patient['matching_name'] == patient['surname'] + ' ' + patient['given_name']
        assert patient['phone'] is None
        for row, key in [(2, 'warehouse'), (6, 'counterparty'), (7, 'author'), (8, 'comment')]:
            assert (sheet.cell_value(row, 1) or None) == expected[key]
        services = []
        for row in range(12, sheet.nrows):
            assert [sheet.cell_type(row, c) for c in range(5)] == [1, 1, 2, 2, 2]
            services.append(dict(zip(['name', 'doctor', 'quantity', 'unit_price', 'amount'],
                                     sheet.row_values(row)[:2] +
                                     [money(sheet.cell_value(row, c)) for c in range(2, 5)])))
        assert services == expected['services']
        assert money(sum((Decimal(s['amount']) for s in services), Decimal(0))) == expected['revenue']
        if 'duplicate_of' in case:
            assert data == (ROOT / case['duplicate_of']).read_bytes()
    dates = {name: case['expected']['visit_date'] for name, case in manifest['files'].items()
             if 'expected' in case}
    assert dates['late_visit.xls'] < dates['normal.xls']
    print('PASS: 5 readable BIFF8 files; 1 expected corrupt file; hashes and normalized values match')


if __name__ == '__main__':
    main()
