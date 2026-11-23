# A01: синтетические BIFF8

Предварительная спецификация: [xls-format.md](../../../docs/adr/xls-format.md).
Здесь нет значений или байтов оригиналов. Зависимости локальных утилит закреплены
в командах; runtime-зависимость reader добавляет A03 в своём модуле.

Из корня репозитория:

```sh
uv run --no-project --with xlwt==1.3.0 python tests/fixtures/synthetic/generate.py
uv run --no-project --with xlrd==2.0.2 python tests/fixtures/synthetic/verify.py
```

`normal.xls` — одна услуга; `multiple_services.xls` — две услуги и различие цены
и суммы; `empty_optional.xls` — пустой комментарий; `late_visit.xls` — новый
визит задним числом; `exact_duplicate.xls` — точная копия normal;
`corrupted.xls` — OLE-сигнатура с повреждённым содержимым, ожидается XLS_CORRUPT.
Все читаемые файлы содержат пустые склад и контрагента, пустую строку 10.
`expected.json` содержит нормализованные поля, суммы и SHA-256 только синтетики.
Проверка повреждённого файла считается успешной при отказе reader.
Фикстуры не покрывают отсутствующие в образцах телефоны или serial-даты.
