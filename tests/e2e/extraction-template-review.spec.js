const { test, expect } = require('@playwright/test');
const path = require('node:path');

const frontend = path.resolve(__dirname, '../../misra-frontend');
const box = {x: .12, y: .22, width: .53, height: .11};
const questions = [
  {id: 'q1', question_number: '1', question_text: 'Choose the matching option.', max_score: 3},
  {id: 'q3', question_number: '3', question_text: 'Explain the result.', max_score: 3},
];

test('template findings preserve edits and recover a continuation from its original page', async ({ page }, info) => {
  // Serve checked-in assets in-process so the fixture needs no app server or provider.
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== '127.0.0.1') return route.abort();
    const file = path.resolve(frontend, '.' + url.pathname);
    if (!file.startsWith(frontend + path.sep)) return route.abort();
    await route.fulfill({path: file}).catch(() => route.fulfill({status: 404, body: 'Fixture asset unavailable'}));
  });
  const review = {attempt_id: 'a'.repeat(32), version: 0, decisions: {}, findings: [
    {id: 0, code: 'response_cell_unconfirmed', page_index: 0, question_number: '1', cell: 1, box},
    {id: 1, code: 'overflow_ink', page_index: 1, box: {...box, y: .48}},
    {id: 2, code: 'low_or_ambiguous_alignment', page_index: 2, candidate_page: 3},
  ]};
  let reject = true, recovered = false, recoveryPage;
  const submission = {id: 'paper', exam_id: 'exam', page_count: 3, status: 'error',
    extracted_student_name: 'Synthetic template review'};
  const report = () => ({
    submission, template_review: review, unmatched_segments: [], coverage: {issues: []},
    questions: questions.map(question => ({question, mapping_flags: [], sources: recovered && question.id === 'q3'
      ? [{id: 'recovered', page_index: 1, extracted_text: 'The working continues on page 2.', ocr_segment: {bounding_box: {...box, y: .48}}}]
      : []})),
    readiness: {bulk_grading_allowed: false, can_reprocess: true, blocking_reasons: ['Template checks stopped extraction on this paper.']},
  });
  await page.route('**/api/**', async route => {
    const request = route.request(), endpoint = new URL(request.url()).pathname;
    if (endpoint === '/api/auth/me') return route.fulfill({json: {id: 'synthetic-teacher', role: 'teacher'}});
    if (endpoint.endsWith('/jobs')) return route.fulfill({json: {items: []}});
    if (endpoint.endsWith('/extraction-review')) return route.fulfill({json: report()});
    if (endpoint.endsWith('/source-locations')) return route.fulfill({json: {sources: {}}});
    if (endpoint.endsWith('/template-review')) {
      const body = request.postDataJSON();
      if (reject) return route.fulfill({status: 503, json: {detail: 'Synthetic save rejected. Try again.'}});
      expect(body.attempt_id).toBe(review.attempt_id);
      expect(body.version).toBe(review.version);
      review.version++;
      review.decisions[body.finding_id] = {observation: body.observation, note: body.note};
      return route.fulfill({json: review});
    }
    if (endpoint.endsWith('/reextract')) {
      recoveryPage = Number(endpoint.split('/').at(-2));
      return route.fulfill({json: {page_index: recoveryPage, question_numbers: ['3'],
        segments: [{question_number: '3', text: 'The working continues on page 2.'}], preview_signature: 'synthetic'}});
    }
    if (endpoint.endsWith('/confirm-reextract')) {
      recovered = true;
      return route.fulfill({json: {...report(), recovery: {page_index: recoveryPage, created_source_count: 1}}});
    }
    if (/\/pages\/\d+$/.test(endpoint)) {
      const index = Number(endpoint.split('/').at(-1));
      const drawing = [
        '<text x="72" y="135">Question 1 · select one option</text><rect x="72" y="198" width="318" height="99" fill="none" stroke="#64748b"/><text x="75" y="342">A</text><text x="148" y="342">B</text><text x="221" y="342">C</text><circle cx="154" cy="335" r="18" fill="none" stroke="#18263a" stroke-width="3"/>',
        '<text x="72" y="150">Question 3 · explain the result</text><rect x="72" y="192" width="318" height="180" fill="none" stroke="#64748b"/><text x="85" y="469" font-style="italic">Continued from question 3</text><text x="85" y="505" font-style="italic">The result follows from step 2.</text>',
        '<text x="72" y="154" transform="rotate(12 72 154)">Synthetic skewed page</text>',
      ];
      return route.fulfill({contentType: 'image/svg+xml', body: `<svg xmlns="http://www.w3.org/2000/svg" width="600" height="900"><rect width="600" height="900" fill="white"/><g fill="#18263a" font-family="system-ui" font-size="21"><text x="72" y="67">Synthetic exam · page ${index + 1}</text>${drawing[index]}</g></svg>`});
    }
    await route.fulfill({json: {}});
  });
  await page.goto('/app/extraction.html?exam_id=exam&submission_id=paper');
  await expect(page.getByRole('heading', { name: 'Check the original paper' })).toBeVisible();
  await expect(page.getByText('Page could not be matched confidently').first()).toBeVisible();
  const form = page.locator('#template-decision');
  const save = form.getByRole('button', {name: 'Save observation'});
  await expect(save).toBeDisabled();
  await expect(page.locator('#start-grading')).toBeDisabled();
  await form.getByRole('button', {name: 'Inspect original page'}).click();
  await expect(page.locator('#extraction-image')).toHaveJSProperty('complete', true);
  await expect(page.locator('#template-region')).toBeVisible();
  await expect(page.locator('#extraction-image')).toHaveAttribute('src', /pages\/0$/);
  await form.getByLabel('What do you see?').selectOption('circled_choice');
  const note = form.getByLabel('Note about this paper');
  await note.fill('Q1 choice B is circled below the cell.');
  await save.click();
  await expect(page.locator('#template-feedback')).toHaveText('Synthetic save rejected. Try again.');
  await expect(note).toHaveValue('Q1 choice B is circled below the cell.');
  await page.screenshot({path: info.outputPath('extraction-rejected-save.png'), fullPage: true, animations: 'disabled'});
  expect(review.version).toBe(0);
  reject = false;
  await save.click();
  await expect(page.locator('#template-feedback')).toHaveText('Observation saved for this paper.');
  await page.reload();
  await expect(note).toHaveValue('Q1 choice B is circled below the cell.');
  await expect(page.getByRole('button', {name: /Response cell looks empty.*Review saved/})).toBeVisible();
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => {
      MisraTheme.set(theme);
      window.scrollTo(0, 0);
    }, theme);
    await expect(page.locator('#extraction-image')).toHaveJSProperty('complete', true);
    await page.screenshot({path: info.outputPath(`extraction-${theme}.png`), fullPage: true, animations: 'disabled'});
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize().width);
  }
  await page.getByRole('button', {name: /Ink outside an answer region.*Page 2/}).click();
  await form.getByRole('button', {name: 'Inspect original page'}).click();
  await expect(page.locator('#extraction-image')).toHaveAttribute('src', /pages\/1$/);
  await form.getByLabel('What do you see?').selectOption('continuation');
  await note.fill('The work continues Q3.');
  await save.click();
  await expect(page.getByRole('button', {name: /Ink outside an answer region.*Review saved/})).toBeVisible();
  await page.screenshot({path: info.outputPath('extraction-continuation.png'), fullPage: true, animations: 'disabled'});
  await form.getByRole('button', {name: 'Recover answer on this page'}).click();
  await page.locator('#recovery-questions').getByLabel('Question 3').check();
  await page.getByRole('button', {name: 'Re-extract selected answers'}).click();
  await expect(page.locator('#recovery-preview')).toContainText('The working continues on page 2.');
  await page.getByRole('button', {name: 'Save recovered answers'}).click();
  await expect(page.locator('#template-feedback')).toContainText('Recovered answer saved.');
  expect(recovered).toBe(true);
  expect(recoveryPage).toBe(1);
  await expect(page.locator('[data-source="recovered"] textarea')).toHaveValue('The working continues on page 2.');
  await expect(page.locator('#start-grading')).toBeDisabled();
  await page.evaluate(() => {
    localStorage.setItem('misra-language', 'ar');
    MisraLocale.apply();
    window.dispatchEvent(new Event('misra:language'));
  });
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
  await expect(page.locator('#template-findings')).toContainText('حبر خارج منطقة الإجابة');
  await expect(form.getByLabel('ملاحظة على هذه الورقة')).toHaveValue('The work continues Q3.');
  await page.reload();
  await expect(page.locator('[data-source="recovered"] textarea')).toHaveValue('The working continues on page 2.');
});
