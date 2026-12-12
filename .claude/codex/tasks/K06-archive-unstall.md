# K06 · Разморозить очередь архива (приоритет выше K05)

Живые данные владельца (12.12): очередь из 15 источников стоит с 4 декабря.
- 7 источников: `Conversation read HTTP 403`, сейчас это state `error` с повтором через 120 с. Один из них в job-состоянии `submitting` с 30 ноября.
- 6 источников `pending`, готовы к переносу, но до браузера не доходит: бюджет `--once` 360 с сгорает на чтениях 403 (≈1 в минуту из-за pace_chat_read), итог `batch_limit`.
- 2 `temporary_error` (DNS).
- Дневной запуск таймера умер при распаковке PyInstaller (диск C: был забит): `VCRUNTIME140.dll` 0 байт во временной папке, status.json не тронут, `automatic_error` пустой. Пульт считает, что всё ок.

Сделать (файлы: `archive_worker.py`, `archive_desktop.py`, `archive_control.py`, `archive_schedule.py`, тесты `test_archive_worker.py`, `test_archive_queue.py`, `test_archive_priority.py`, `test_archive_control.py`, `test_archive_schedule.py`):

1. **403 при чтении** → новое состояние очереди `forbidden`: бэкофф 1 ч → 6 ч → 24 ч → 7 сут (по счётчику в `checks`), в `blocked_sources` не теряется, в отчёте отдельным полем `forbidden_sources`. Никогда не удалять и не повторять отправку для такого источника. Job в `submitting` при 403 остаётся `submitting` (сверка дубля позже), только откладывается.
2. **Порядок**: в одном прогоне сначала источники с job `pending`/`copied`/`deleting`, у которых нет свежего 403; `forbidden` и `error` в конце; не больше 2 чтений `forbidden` за прогон. Цель: 6 готовых `pending` доходят до записи в первом же прогоне при 7 источниках 403.
3. **Живость запуска**: `ArchiveControl._start` после Popen ждёт до 15 с: если процесс завершился с ненулевым кодом или вышел, не обновив `status.json` (heartbeat_at/completed_at новее started_at), бросает `ControlError('Архиватор не запустился (код N). Проверьте место на диске и worker.log.')`. Таймер кладёт это в `automatic_error`, как уже умеет. Не блокировать UI-поток дольше, чем сейчас: если вызывается из UI, проверку вести в фоне и писать результат туда же.
4. **Место на диске**: перед запуском `shutil.disk_usage` для `%TEMP%` и `%LOCALAPPDATA%`; меньше 500 МБ → `ControlError('Мало места на диске …')` без запуска.
5. Тихие выходы воркера (`main`: замок занят, `prepare_with_retry` вернул None при наличии `stop`) пишут в `status.json` note `skipped_busy` / `stopped` с `completed_at`, а не молчат.

Критерии: новые тесты на каждый пункт, включая сценарий «7×403 + 6 pending → pending отправлены в одном прогоне»; весь CI зелёный (Windows-набор тоже). Один коммит. Ничего не трогать на живой Станции и в живом `%LOCALAPPDATA%`. Отчёт: файлы, вывод тестов.
