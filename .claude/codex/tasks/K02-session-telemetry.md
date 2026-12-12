# K02 · Запись телеметрии голосового сеанса для разбора «скрежета»

Контекст: открытый вопрос №1 книги (гл. 15, 35): нужны синхронные данные именно в момент скрежета. Счётчики уже перечислены в `diagnostics.py` (COUNTERS, NETEQ).

Цель: `tools/session_recorder.py` (Windows и Linux, только stdlib + существующий `backend`): раз в секунду через уже открытое SSH-соединение (как `station_snapshot.py`) читает `alisa-standalone status`, пишет JSONL в `%LOCALAPPDATA%\KasControl\Diagnostics\session-<ts>.jsonl` (на Linux `~/.local/state/kas-control/`). Горячая клавиша/ввод Enter ставит метку `{"mark":"скрежет"}` с временем. По Ctrl+C печатает сводку: дельты счётчиков за 5 с до каждой метки против медианы сеанса.

Без текста реплик, ID аккаунта и токенов (тот же принцип, что в `diagnostics.py`).

Файлы: `tools/session_recorder.py`, `test_session_recorder.py` (фейковый поток статусов, проверка дельт, отсутствия приватных полей, устойчивость к пропущенному тику и SSH-ошибке).

Критерии: тест проходит на Linux (`python -m pytest test_session_recorder.py`), добавлен в список python-linux в CI; один коммит. Отчёт: файлы, вывод тестов, пример сводки.
