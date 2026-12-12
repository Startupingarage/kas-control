import {expect, test, type Page} from '@playwright/test';
import type {Overview} from '../src/api';
import type {StationHealthReport} from '../src/StationHealth';

const overview: Overview = {
  project_sessions: true,
  project_status: {prepared: {demo: 8}, hot_preparation: true, archive: {available: false}},
  projects: [{id: 'demo', name: 'Домашние проекты'}],
  current: {project_id: 'demo', key: '', chat_id: '', title: '', conversation_id: '', phase: 'idle', voice: 'orbit'},
  router_ready: true,
  native_commands: [],
  routes: [{phrase: 'домашний чат', chat_id: '', project_id: 'demo', title: '', project_name: 'Домашние проекты'}],
};

const healthy: StationHealthReport = {
  overall: 'ok',
  checks: [
    {name: 'voice', status: 'ok', detail: {}},
    {name: 'prepare_chats_v1', status: 'ok', detail: {}},
    {name: 'routes', status: 'ok', detail: {projects: 1}},
    {name: 'router_status', status: 'ok', detail: {age_s: 4}},
    {name: 'project_pool', status: 'ok', detail: {loaded_empty: 8, deficit: 0, target_per_project: 8}},
    {name: 'router_process', status: 'ok', detail: {}},
    {name: 'init_hook', status: 'ok', detail: {}},
    {name: 'pending', status: 'ok', detail: {}},
    {name: 'dns', status: 'ok', detail: {}},
    {name: 'boot_id', status: 'ok', detail: {}},
    {name: 'uptime', status: 'ok', detail: {seconds: 192584}},
    {name: 'memory', status: 'ok', detail: {kib: 86016}},
  ],
};

const emptyPool: StationHealthReport = {
  overall: 'warn',
  checks: healthy.checks.map(check => check.name === 'project_pool'
    ? {...check, status: 'warn', detail: {loaded_empty: 0, deficit: 8, target_per_project: 8}}
    : check),
};

type FixtureWindow = Window & {__stationCalls: string[]; __finishStationHealth: () => void};

async function openHealth(page: Page, report: StationHealthReport) {
  await page.addInitScript(({overview, report}) => {
    const w = window as FixtureWindow;
    w.__stationCalls = [];
    w.pywebview = {api: {
      bootstrap: async () => {
        w.__stationCalls.push('bootstrap');
        return {ok: true, data: overview};
      },
      archive_status: async () => ({ok: true, data: {available: false}}),
      station_health: () => {
        w.__stationCalls.push('station_health');
        return new Promise(resolve => {
          w.__finishStationHealth = () => resolve({ok: true, data: report});
        });
      },
    }};
  }, {overview, report});

  await page.goto('/');
  await page.getByText('Диагностика и версия', {exact: true}).click();
  return page.getByRole('region', {name: 'Здоровье станции'});
}

function calls(page: Page) {
  return page.evaluate(() => (window as FixtureWindow).__stationCalls);
}

async function runHealth(page: Page) {
  const check = page.getByRole('button', {name: 'Проверить станцию'});
  await check.click();
  await expect(page.getByRole('button', {name: 'Проверяется…'})).toBeDisabled();
  await expect.poll(() => calls(page)).toEqual(['bootstrap', 'station_health']);
  await page.evaluate(() => (window as FixtureWindow).__finishStationHealth());
  await expect(check).toBeEnabled();
}

test('показывает 12 проверок после ручного запуска', async ({page}) => {
  const health = await openHealth(page, healthy);
  await expect(health.getByRole('status')).toHaveText('');
  expect(await calls(page)).toEqual(['bootstrap']);
  await runHealth(page);

  await expect(health.getByRole('status')).toHaveText('Итог · В норме');
  await expect(health.getByRole('listitem')).toHaveCount(12);
  await expect(health.locator('details[open]')).toHaveCount(0);
  await health.getByText('Доступная память', {exact: true}).click();
  await expect(health.getByText('84 МиБ')).toBeVisible();
  expect(await calls(page)).toEqual(['bootstrap', 'station_health']);
});

test('раскрывает предупреждение о пустом пуле над штатными проверками', async ({page}, testInfo) => {
  await page.setViewportSize({width: 1200, height: 1050});
  const health = await openHealth(page, emptyPool);
  await runHealth(page);

  await expect(health.getByRole('status')).toHaveText('Итог · Предупреждение');
  const first = health.getByRole('listitem').first();
  await expect(first.getByText('Запас пустых чатов')).toBeVisible();
  await expect(first.getByText('Готово 0 · Не хватает 8 · Цель 8 на проект')).toBeVisible();
  await expect(health.locator('details[open]')).toHaveCount(1);
  await health.screenshot({path: testInfo.outputPath('station-health-warn.png')});
});

test('раскрывает ошибки проверок перед предупреждениями', async ({page}) => {
  const failed: StationHealthReport = {
    overall: 'fail',
    checks: emptyPool.checks.map(check => check.name === 'router_process' ? {...check, status: 'fail'} : check),
  };
  const health = await openHealth(page, failed);
  await runHealth(page);

  await expect(health.getByRole('status')).toHaveText('Итог · Ошибка');
  const rows = health.getByRole('listitem');
  await expect(rows.nth(0).getByText('Процесс обработчика не найден.')).toBeVisible();
  await expect(rows.nth(1).getByText('Готово 0 · Не хватает 8 · Цель 8 на проект')).toBeVisible();
  await expect(health.locator('details[open]')).toHaveCount(2);
});

test('показывает потерю связи без повторного запроса', async ({page}) => {
  await page.clock.install();
  const health = await openHealth(page, {overall: 'fail', checks: [], error: 'Нет связи со станцией'});
  await page.clock.fastForward(30_000);
  expect(await calls(page)).toEqual(['bootstrap']);
  await runHealth(page);

  await expect(health.getByRole('status')).toContainText('Итог · Ошибка');
  await expect(health.getByText('Нет связи со станцией', {exact: true})).toBeVisible();
  await expect(health.getByRole('list')).toHaveCount(0);
  await page.clock.fastForward(30_000);
  expect(await calls(page)).toEqual(['bootstrap', 'station_health']);
});
