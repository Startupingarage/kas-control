# K05 · Кнопка «Здоровье станции» в пульте

Контекст: `tools/station_check.sh` (K01) печатает одну JSON-строку с 12 проверками. Пульт уже ходит на Станцию по SSH (`backend.py`, `station_snapshot.py`) и имеет раздел «Диагностика и версия» (`management.py:diagnostics`, `desktop.py:136`, фронт в `frontend/src`).

Цель: в «Диагностике и версии» кнопка «Проверить станцию». Нажатие: бэкенд отправляет содержимое `tools/station_check.sh` в `sh -s` одним SSH-вызовом (как остальные команды, через `Controller().station.run` или существующий транспорт; скрипт вшить в сборку через PyInstaller datas в `build-modern.ps1`), парсит JSON, отдаёт во фронт. Фронт показывает общий итог (ok/warn/fail) и список проверок с человеческими русскими подписями; warn и fail раскрыты сверху. Пока идёт проверка, кнопка занята; ошибка SSH показывается как fail «Нет связи со станцией», без деталей исключения.

Только чтение. Без автоповтора и без опроса по таймеру.

Файлы: `management.py`, `desktop.py` (новый метод моста `station_health`), `frontend/src/*` (компонент), `frontend/tests/health.spec.ts` (демо-фикстура: ok, warn с пустым пулом, fail без связи), `test_management.py` (парсинг, битый JSON, таймаут), `build-modern.ps1`.

Критерии: `pnpm build`, Playwright и pytest зелёные в CI; метод моста проходит ту же проверку origin, что остальные (`test_voice_control.py::test_only_same_local_page_can_use_bridge` не ломается); один коммит. Отчёт: файлы, вывод тестов, скрин из Playwright.
