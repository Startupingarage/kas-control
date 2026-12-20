import { expect, test } from '@playwright/test';
import { setupStudio } from './studio-fixture';

test('tactile odometer renders archive counters and finish toggle switches graphite/aluminium', async ({ page }) => {
  await page.setViewportSize({ width: 980, height: 640 });
  await setupStudio(page, { view: 'archive', queue: true });

  await expect(page.locator('.archive-metrics .tactile-odometer-host .od')).toHaveCount(3);
  await expect(page.locator('.archive-metrics strong')).toHaveText(['2', '2', '1']);
  await expect(page.locator('.archive-metrics .od-red')).toHaveCount(1);

  const cellBox = await page.locator('.archive-metrics .od-cell').first().boundingBox();
  expect(cellBox).not.toBeNull();
  expect(cellBox!.width).toBeGreaterThan(12);
  expect(cellBox!.height).toBeGreaterThan(24);

  const lamp = page.locator('.tactile-lamp');
  await expect(lamp).toHaveClass(/ready/);
  const lampBox = await lamp.boundingBox();
  expect(lampBox).not.toBeNull();
  expect(lampBox!.width).toBeCloseTo(11, 0);
  expect(lampBox!.height).toBeCloseTo(11, 0);

  const aluminium = page.getByRole('button', { name: 'Алюминий', exact: true });
  const graphite = page.getByRole('button', { name: 'Графит', exact: true });
  await expect(graphite).toHaveAttribute('aria-pressed', 'true');

  await aluminium.click();
  await expect(aluminium).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('html')).toHaveAttribute('data-finish', 'aluminium');
  expect(await page.evaluate(() => localStorage.getItem('tui-finish'))).toBe('aluminium');

  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
  expect(overflow).toBe(false);

  // Verify placeholder <-> numeric transition on remaining counter
  await page.evaluate(() => (window as any).__setArchive({ remaining: undefined }));
  await page.getByRole('button', { name: 'Обновить состояние', exact: true }).click();
  await expect(page.locator('.archive-metrics .tactile-odometer-placeholder')).toHaveText('—');
  await expect(page.locator('.archive-metrics .tactile-odometer-host .od')).toHaveCount(2);

  await page.evaluate(() => (window as any).__setArchive({ remaining: 14 }));
  await page.getByRole('button', { name: 'Обновить состояние', exact: true }).click();
  await expect(page.locator('.archive-metrics .tactile-odometer-host .od')).toHaveCount(3);
  await expect(page.locator('.archive-metrics strong')).toHaveText(['2', '14', '1']);

  // Verify Ctrl+K dialog contrast/readability and single-well input in aluminium finish
  await page.keyboard.press('Control+k');
  await expect(page.getByRole('dialog')).toBeVisible();
  const pickerInputStyle = await page.locator('.studio-project-dialog .picker-create input').evaluate(el => {
    const cs = getComputedStyle(el);
    return { bg: cs.backgroundColor, shadow: cs.boxShadow };
  });
  expect(pickerInputStyle.bg).toBe('rgba(0, 0, 0, 0)');
  expect(pickerInputStyle.shadow).toBe('none');
  await page.getByLabel('Поиск проектов').fill('Кухня');
  await expect(page.getByRole('dialog').getByRole('button', { name: 'Кухня и рецепты', exact: true })).toBeVisible();
  await page.keyboard.press('Escape');

  // Verify session-state stays inside session-dock on 980x640
  const dockBox = await page.locator('.session-dock').boundingBox();
  const stateBox = await page.locator('.session-state').boundingBox();
  expect(dockBox).not.toBeNull();
  expect(stateBox).not.toBeNull();
  expect(stateBox!.y).toBeGreaterThanOrEqual(dockBox!.y - 1);
  expect(stateBox!.y + stateBox!.height).toBeLessThanOrEqual(dockBox!.y + dockBox!.height + 1);

  // Verify active conversation stage-actions never overlap studio-wave on 980x640
  await page.getByRole('button', { name: 'Разговор', exact: true }).click();
  await page.getByRole('button', { name: 'Открыть новый разговор', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Восстановить разговор', exact: true })).toBeVisible();
  const actionsBox = await page.locator('.stage-actions').boundingBox();
  const waveBox = await page.locator('.studio-wave').boundingBox();
  expect(actionsBox).not.toBeNull();
  expect(waveBox).not.toBeNull();
  expect(actionsBox!.x + actionsBox!.width).toBeLessThanOrEqual(waveBox!.x + 1);

  // Verify VoicePicker modal sits above .stage-actions (no stacking context bleed)
  await page.getByRole('button', { name: /Голос:/ }).click();
  const voiceDialog = page.getByRole('dialog', { name: 'Голос Каса' });
  await expect(voiceDialog).toBeVisible();
  const topIsDialog = await page.evaluate(() => {
    const dlg = document.querySelector('.dialog');
    if (!dlg) return false;
    const r = dlg.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return !!hit && dlg.contains(hit);
  });
  expect(topIsDialog).toBe(true);
  await page.keyboard.press('Escape');

  await graphite.click();
  await expect(page.locator('html')).toHaveAttribute('data-finish', 'graphite');
});
