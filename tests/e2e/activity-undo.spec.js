const {test, expect} = require('@playwright/test');
const {staticWorkspace} = require('./fixtures/static-workspace');

async function openActivity(page) {
  await staticWorkspace(page);
  const calls = [];
  const state = {status: 'processing', updated_at: new Date(Date.now() - 6 * 60_000).toISOString()};
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname.replace('/api', '');
    if (path === '/auth/me') return route.fulfill({json: {id: 'teacher', role: 'teacher', full_name: 'Synthetic'}});
    if (path === '/jobs') return route.fulfill({json: {active_count: 1, items: [{id: 'job', job_type: 'grade_submission', exam_id: 'exam', submission_id: 'paper', status: state.status, progress_percent: 20, progress_message: 'Processing', updated_at: state.updated_at}]}});
    if (path === '/jobs/job/control/pause') { calls.push(path); state.status = 'pausing'; return route.fulfill({json: {id: 'job', status: 'pausing'}}); }
    return route.fulfill({json: {}});
  });
  await page.goto('/app/activity.html?exam_id=exam');
  return {calls, state};
}

test('activity pause waits through undo window and sends once when requested now', async ({page}) => {
  const {calls} = await openActivity(page);
  await page.getByRole('button', {name: 'Pause'}).click();
  expect(calls).toEqual([]);
  await page.getByRole('button', {name: 'Do it now'}).click();
  await expect.poll(() => calls).toEqual(['/jobs/job/control/pause']);
});

test('activity undo sends no pause request', async ({page}) => {
  const {calls} = await openActivity(page);
  await page.getByRole('button', {name: 'Pause'}).click();
  await page.getByRole('button', {name: 'Undo'}).click();
  await page.waitForTimeout(50);
  expect(calls).toEqual([]);
});

test('activity shows a stale pausing hint and keep running control', async ({page}) => {
  const {state} = await openActivity(page);
  state.status = 'pausing';
  await page.getByRole('button', {name: 'Refresh'}).click();
  await expect(page.locator('#activity-host')).toContainText('Last update');
  await expect(page.locator('#activity-host')).toContainText('Still waiting for a safe checkpoint');
  await expect(page.getByRole('button', {name: 'Keep running'})).toBeVisible();
});
