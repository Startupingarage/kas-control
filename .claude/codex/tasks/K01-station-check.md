# K01 · station_check.sh: read-only проверка здоровья Станции

Цель: один скрипт, который запускается на Станции по SSH (`ssh station sh -s < tools/station_check.sh`) и печатает одну JSON-строку с результатом проверок. Ничего не пишет и не перезапускает.

Файлы: новый `tools/station_check.sh` (POSIX sh, busybox-совместимый, без bash-измов), новый `tools/test_station_check.sh` (фейковая Станция во временном каталоге, как в `router/test_install.sh`), строка в `docs/USER_GUIDE.md` про запуск.

Проверки (пути из Project Book гл. 29, см. `station_snapshot.py`, `router/README.md`):
- `/data/opt/alisa-standalone/bin/alisa-standalone` есть и исполняемый; `status` отвечает JSON, phase и agent_connected.
- клиент сообщает поддержку `prepare_chats_v1`.
- `/data/opt/kas-command-router/routes.json` валиден, режим проектов, число проектов.
- `/run/kas-command-router/status.json` свежий (возраст < 120 c), ready.
- `project-pool.json`: заготовок на проект, дефицит до 8.
- процесс маршрутизатора жив, `/etc/init.d/S99zkasroutes` есть.
- `pending.json` отсутствует (иначе warn).
- DNS: `/etc/resolv.conf.head` существует (warn если нет), boot_id, uptime, свободная память.
Каждая проверка: `{"name","status":"ok|warn|fail","detail"}`; итог `overall`. Корень путей переопределяется `KAS_ROOT` для тестов.

Критерии приёмки: `sh -n` чисто; `sh tools/test_station_check.sh` проходит на здоровой, сломанной (нет routes.json) и частичной (pending.json, пустой пул) фейковой Станции; скрипт не содержит rm/mv/kill/записи вне /tmp; добавлен шаг в `.github/workflows/ci.yml` (job router).

Отчёт: список файлов, вывод тестов, пример JSON здоровой Станции. Один коммит.
