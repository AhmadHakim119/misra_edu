const {test, expect} = require('@playwright/test');
const {staticWorkspace} = require('./fixtures/static-workspace');

test('consolidated review panel keeps a shared OCR caveat once and promotes the real concern', async ({page}) => {
  await staticWorkspace(page);
  await page.route('**/api/**', route => route.fulfill({json: {id: 'teacher', role: 'teacher', full_name: 'Synthetic'}}));
  await page.goto('/app/grading.html');
  await page.waitForFunction(() => Boolean(window.MisraReviewSummary));
  const html = await page.evaluate(() => {
    const definitions = [{id: 'method', title: 'Method'}, {id: 'result', title: 'Justified recommendation'}];
    return window.MisraReviewSummary.render({
      needs_review: true,
      criteria_scores: definitions.map(item => ({criterion_id: item.id})),
      review_explanation: {items: [{title: 'Verification requested review', criterion_id: 'result', reason: 'No recommendation is visible in the cited work.'}]},
      grading_raw_response: {verification: {status: 'needs_review', summary: 'OCR evidence remains uncalibrated.', criteria: [
        {criterion_id: 'method', explanation: 'This relies on untrusted OCR evidence.'},
        {criterion_id: 'result', explanation: 'No recommendation is visible in the cited work.'},
      ]}}
    }, definitions);
  });
  await page.setContent(html);
  await expect(page.getByLabel('AI review summary')).toContainText('Justified recommendation');
  await expect(page.getByLabel('AI review summary')).toContainText('No recommendation is visible');
  await expect(page.locator('body')).toContainText('AI confidence is uncalibrated');
  expect((html.match(/untrusted OCR/gi) || []).length).toBeLessThanOrEqual(1);
});
