# K07 · Локальная библиотека разговоров (теневой режим)

Решение владельца: архив переезжает на локальные файлы, печать в резервный чат потом отключим. Этот шаг ТЕНЕВОЙ: нынешний поток копирования и удаления не меняется вообще.

Факт из кода: воркер уже сохраняет `source-<cid>-<sha>.json` (`visible_snapshot`, `archive_worker.py`) для каждого источника в `pending`. Нужно превратить это в читаемую и проверяемую библиотеку.

Сделать:
1. `archive_library.py`:
   - `render(snapshot, record)` → Markdown-блок: заголовок с датой (локальное время из create_time), реплики «Ты:» / «Кас:» по ветке `record` (`voice_archive.make_record`), без скрытых сообщений. Блок обёрнут маркерами `<!-- kas-library:v1 <cid> <sha256> -->` … `<!-- /kas-library -->`.
   - `store(root, project_id, project_title, snapshot, record)` → дописывает блок в `Library/<safe project title> (<project_id>)/<YYYY-MM>.md` (месяц по create_time беседы), идемпотентно по (cid, sha): повтор не дублирует, новая sha той же cid добавляет новый блок с пометкой «обновлено». Запись атомарная (tmp + os.replace), UTF-8 без BOM, LF.
   - `verify(root, project_id, cid, sha)` → True только если блок с этим маркером есть и sha256 канонического текста блока совпадает с записанным в `index.json` рядом. Это будущий критерий удаления, сейчас ни к чему не подключать.
   - корень по умолчанию `%LOCALAPPDATA%\KasControl\Library`, параметр для тестов.
2. В `archive_worker.py` после сохранения снимка (`state='pending'`) и в `prepare_batch`/конце прохода вызвать `store(...)` в try/except: ошибка библиотеки пишется в отчёт как `library_error`, но НЕ влияет на копирование, удаление и состояния job.
3. Одноразовый импорт: `python archive_library.py --backfill` проходит все существующие `source-*.json` в Archive и раскладывает их (для 6 зависших pending и всего, что уже лежит).
4. Пустые сессии (`empty_session`) в библиотеку не пишутся.

Файлы: `archive_library.py`, `archive_worker.py`, `test_archive_library.py`, добавить тест в python-linux CI.

Критерии: тесты на рендер, идемпотентность, обновление sha, verify (подделка текста блока → False), сбой записи не ломает job (мок), backfill; весь CI зелёный; один коммит. Живой %LOCALAPPDATA% не трогать. Отчёт: файлы, вывод тестов, пример Markdown на синтетике.
