import {useState} from 'react';
import {Activity, ChevronRight} from 'lucide-react';
import {call} from './api';

const checkLabels = {
  voice: 'Голосовой модуль',
  prepare_chats_v1: 'Подготовка чатов',
  routes: 'Маршруты проектов',
  router_status: 'Статус обработчика',
  project_pool: 'Запас пустых чатов',
  router_process: 'Процесс обработчика',
  init_hook: 'Автозапуск обработчика',
  pending: 'Незавершенное переключение',
  dns: 'Настройки DNS',
  boot_id: 'Данные о загрузке',
  uptime: 'Время работы станции',
  memory: 'Доступная память',
};

const statusLabels = {ok: 'В норме', warn: 'Предупреждение', fail: 'Ошибка'};
const priority = {fail: 0, warn: 1, ok: 2};
type HealthStatus = keyof typeof statusLabels;
type HealthMetrics = Partial<Record<
  'projects' | 'age_s' | 'target_per_project' | 'loaded_empty' | 'deficit' | 'seconds' | 'kib', number
>>;
type StationHealthCheck = {name: keyof typeof checkLabels; status: HealthStatus; detail: HealthMetrics};
export type StationHealthReport = {overall: HealthStatus; checks: StationHealthCheck[]; error?: string};

const memoryFormat = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 1});

function formatUptime(seconds: number) {
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor(seconds / 3600) % 24;
  const minutes = Math.floor(seconds / 60) % 60;
  if (days) return `${days} дн. ${hours} ч`;
  if (hours) return `${hours} ч ${minutes} мин`;
  if (minutes) return `${minutes} мин ${Math.floor(seconds) % 60} с`;
  return `${Math.floor(seconds)} с`;
}

function describeCheck({name, status, detail}: StationHealthCheck) {
  const ok = status === 'ok';
  switch (name) {
    case 'voice': return ok ? 'Голосовой агент подключен.' : 'Связь с голосовым агентом не подтверждена.';
    case 'prepare_chats_v1': return ok ? 'Подготовка чатов поддерживается.' : 'Поддержка подготовки чатов не подтверждена.';
    case 'routes': {
      if (detail.projects === undefined) return 'Не удалось прочитать маршруты проектов.';
      const mode = ok ? 'Режим проектов включен' : 'Режим проектов выключен';
      return `${mode} · Проектов ${detail.projects}`;
    }
    case 'router_status': {
      if (detail.age_s === undefined) return 'Не удалось прочитать статус обработчика.';
      if (detail.age_s < 0) return `Время записи статуса на ${-detail.age_s} с позже времени станции.`;
      const age = `Статус обновлен ${detail.age_s} с назад`;
      return ok ? age : `Готовность обработчика не подтверждена. ${age}.`;
    }
    case 'project_pool': {
      const {loaded_empty, deficit, target_per_project} = detail;
      if (loaded_empty === undefined || deficit === undefined) return 'Не удалось проверить запас чатов.';
      const counts = `Готово ${loaded_empty} · Не хватает ${deficit}`;
      return target_per_project === undefined ? counts : `${counts} · Цель ${target_per_project} на проект`;
    }
    case 'router_process': return ok ? 'Процесс обработчика запущен.' : 'Процесс обработчика не найден.';
    case 'init_hook': return ok ? 'Скрипт автозапуска найден.' : 'Скрипт автозапуска отсутствует.';
    case 'pending': return ok ? 'Ожидающих переключений нет.' : 'Осталось незавершенное переключение.';
    case 'dns': return ok ? 'Дополнительная настройка DNS не найдена.' : 'Найдена дополнительная настройка DNS.';
    case 'boot_id': return ok ? 'Данные о загрузке доступны.' : 'Данные о загрузке недоступны.';
    case 'uptime': return detail.seconds === undefined ? 'Время работы недоступно.' : formatUptime(detail.seconds);
    case 'memory': {
      if (detail.kib === undefined) return 'Не удалось узнать объем доступной памяти.';
      const size = `${memoryFormat.format(detail.kib / 1024)} МиБ`;
      return ok ? size : `Мало доступной памяти · ${size}`;
    }
  }
}

type Props = {busy: boolean; run: (job: () => Promise<void>) => Promise<void>};

export function StationHealth({busy, run}: Props) {
  const [checking, setChecking] = useState(false);
  const [report, setReport] = useState<StationHealthReport | null>(null);

  function check() {
    void run(async () => {
      setChecking(true);
      setReport(null);
      try {
        setReport(await call<StationHealthReport>('station_health'));
      } catch {
        setReport({overall: 'fail', checks: [], error: 'Не удалось проверить станцию'});
      } finally {
        setChecking(false);
      }
    });
  }

  const checks = report ? [...report.checks].sort((a, b) => priority[a.status] - priority[b.status]) : [];

  return <section className="station-health" aria-label="Здоровье станции" aria-busy={checking}>
    <button type="button" className="studio-secondary" disabled={busy || checking} onClick={check}>
      <Activity size={15} aria-hidden="true"/>{checking ? 'Проверяется…' : 'Проверить станцию'}
    </button>
    <div role="status">
      {report && <p className="station-health-result" data-status={report.overall}>
        <strong>Итог · {statusLabels[report.overall]}</strong>
        {report.error && <span>{report.error}</span>}
      </p>}
    </div>
    {checks.length > 0 && <ul className="station-health-list" aria-label="Результаты проверок">
      {checks.map(item => <li key={item.name}>
        <details open={item.status !== 'ok'}>
          <summary>
            <ChevronRight size={14} aria-hidden="true"/>
            <span>{checkLabels[item.name]}</span>
            <span className="station-health-status" data-status={item.status}>{statusLabels[item.status]}</span>
          </summary>
          <p>{describeCheck(item)}</p>
        </details>
      </li>)}
    </ul>}
  </section>;
}
