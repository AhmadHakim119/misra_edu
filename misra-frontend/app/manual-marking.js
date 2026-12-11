/* Manual marks are saved against the displayed paper and rubric revision. */
(function () {
  'use strict';
  const route = MisraWorkspace.page;
  const params = MisraWorkspace.currentURL().searchParams;
  const exam = params.get('exam_id');
  const $ = id => document.getElementById(id);
  const esc = MisraUI.escapeHTML;
  const form = $('manual-form');
  const question = $('manual-question');
  const paper = $('manual-paper');
  const page = $('manual-page');
  const seenPages = new Set();
  let index, row, selection = {}, request = 0, saving = false, dirty = false, loading = false;

  route.guard(() => saving, () => dirty);
  route.listen(window, 'beforeunload', event => {
    if (saving || dirty) { event.preventDefault(); event.returnValue = ''; }
  });

  function say(message) { $('manual-status').textContent = message; }
  function error(message) { $('manual-error').textContent = message; $('manual-error').hidden = !message; }
  function sync() {
    const locked = loading || saving;
    const paperIndex = paper.selectedIndex;
    question.disabled = paper.disabled = locked;
    $('manual-prev').disabled = locked || paperIndex <= 0;
    $('manual-next').disabled = locked || paperIndex >= paper.options.length - 1;
    $('manual-fields').disabled = locked || !row || Boolean(row.blocker);
    const canSave = !locked && row && !row.blocker && row.pages.every(entry => seenPages.has(entry.index));
    $('manual-save').disabled = !canSave || !dirty;
    $('manual-save-next').disabled = !canSave || !dirty || $('manual-next').disabled;
    $('manual-grid').setAttribute('aria-busy', String(locked));
  }

  function updateURL() {
    const url = MisraWorkspace.currentURL();
    url.searchParams.set('question_id', selection.question);
    url.searchParams.set('submission_id', selection.paper);
    MisraWorkspace.replaceRoute(url);
    $('manual-back').href = `grading.html?${new URLSearchParams({exam_id: exam, question_id: selection.question, submission_id: selection.paper})}`;
  }

  function creditOptions(criterion) {
    const binary = criterion.scoring_type === 'binary' || criterion.partial_credit_allowed === false;
    if (row.rubric.scoring_contract !== 'exact' && !binary) return null;
    if (binary) return [{points_earned: 0, label: 'No credit'}, {points_earned: criterion.points, label: 'Full credit'}];
    return [...criterion.performance_levels].sort((left, right) => left.points_earned - right.points_earned);
  }

  function renderRubric() {
    $('manual-prompt').textContent = row.question_text;
    $('manual-reference').hidden = !row.reference_text;
    $('manual-reference').open = false;
    $('manual-key').textContent = row.reference_text || '';
    $('manual-blocker').hidden = !row.blocker;
    $('manual-blocker').textContent = row.blocker || '';
    $('manual-criteria').innerHTML = row.rubric.criteria.map((criterion, position) => {
      const id = `manual-criterion-${position}`;
      const points = row.manual_mark?.marks[criterion.id] ?? '';
      const options = creditOptions(criterion);
      const select = options ? `<select id="${id}" name="${esc(criterion.id)}" required><option value="">Choose credit</option>${options.map(level=>`<option value="${esc(level.points_earned)}" ${points !== '' && Number(points) === level.points_earned ? 'selected' : ''}>${esc(level.label)} · ${esc(level.points_earned)}</option>`).join('')}</select>`
        : `<input id="${id}" name="${esc(criterion.id)}" type="number" min="0" max="${esc(criterion.points)}" step="0.01" value="${esc(points)}" required>`;
      const levels = (criterion.performance_levels || []).map(level=>`<li><strong>${esc(level.label)} · ${esc(level.points_earned)}</strong> ${esc(level.description)}</li>`).join('');
      return `<div class="manual-criterion"><div><label for="${id}">${esc(criterion.title || criterion.id)} · ${esc(criterion.points)} possible</label><p>${esc(criterion.description)}</p></div>${select}${levels ? `<details><summary>Credit levels</summary><ul>${levels}</ul></details>` : ''}</div>`;
    }).join('');
    $('manual-notes').value = row.manual_mark?.notes || '';
    updateTotal();
  }

  function updateTotal() {
    const inputs = [...$('manual-criteria').querySelectorAll('input, select')];
    const value = inputs.every(input => input.value !== '')
      ? new Intl.NumberFormat(undefined,{maximumFractionDigits:2}).format(inputs.reduce((sum,input)=>sum+Number(input.value),0))
      : '—';
    $('manual-total').textContent = `${value} / ${row.rubric.max_score}`;
  }

  function renderPage() {
    const selected = Number(page.value);
    const matches = row.pages.filter(entry => entry.index === selected);
    const host = $('manual-image');
    host.replaceChildren();
    $('manual-open-page').hidden = !matches.length;
    $('manual-page-note').textContent = '';
    if (!matches.length) return;
    const src = MisraAPI.submissionPageUrl(selection.paper, selected);
    $('manual-open-page').href = src;
    $('manual-page-note').textContent = matches.some(entry=>entry.origin === 'template')
      ? 'Template locations are approximate. Check the full original page for the answer.' : 'Check the original page, including work outside any highlight.';
    const image = new Image();
    image.alt = `Original submitted page ${selected+1}`;
    image.addEventListener('load', () => { if (host.contains(image)) { seenPages.add(selected); sync(); } }, {once:true});
    image.addEventListener('error', () => {
      if (!host.contains(image)) return;
      seenPages.delete(selected);
      const retry = document.createElement('button');
      retry.type = 'button'; retry.textContent = 'Reload original page'; retry.addEventListener('click', renderPage);
      host.replaceChildren(retry);
      $('manual-page-note').textContent = 'The original page could not load.';
      sync();
    }, {once:true});
    host.append(image);
    for (const {box, origin} of matches) {
      if (!box) continue;
      const region = document.createElement('span');
      region.className = 'manual-region'; region.dataset.origin = origin; region.setAttribute('aria-hidden','true');
      region.style.left = `${box.x * 100}%`; region.style.top = `${box.y * 100}%`;
      region.style.width = `${box.width * 100}%`; region.style.height = `${box.height * 100}%`;
      host.append(region);
    }
    image.src = src;
  }

  async function loadPaper(message = '') {
    const current = ++request;
    row = null; loading = true; dirty = false; seenPages.clear(); error('');
    $('manual-grid').hidden = true; $('manual-reload').hidden = true;
    say(message || 'Loading the original answer…'); sync(); updateURL();
    try {
      const result = await MisraAPI.manualMarkingPaper(exam, selection.question, selection.paper);
      if (current !== request) return;
      if (result?.question_id !== selection.question || result.submission_id !== selection.paper || !result.rubric?.criteria?.length) throw Error('The selected rubric or paper could not be loaded.');
      row = result;
      page.innerHTML = [...new Set(row.pages.map(entry=>entry.index))].map(index=>`<option value="${esc(index)}">Page ${esc(index+1)}</option>`).join('');
      $('manual-page-field').hidden = page.options.length < 2;
      renderRubric(); renderPage(); $('manual-grid').hidden = false;
      say(`${message ? message+' ' : ''}Paper ${paper.selectedIndex+1} of ${paper.options.length}.${row.recorded_score == null ? '' : ` Recorded mark ${row.recorded_score} of ${row.rubric.max_score}.`}`);
    } catch (failure) {
      if (current !== request) return;
      say(failure.message); $('manual-reload').hidden = false;
    } finally {
      if (current === request) { loading = false; sync(); }
    }
  }

  async function choose(next) {
    const previous = selection;
    if (saving || (dirty && !await MisraWorkspace.confirm('Discard the unsaved criterion marks for this paper?'))) {
      question.value = previous.question; paper.value = previous.paper; return;
    }
    selection = next;
    await loadPaper();
  }

  question.addEventListener('change', () => choose({question:question.value,paper:paper.value}));
  paper.addEventListener('change', () => choose({question:question.value,paper:paper.value}));
  for (const [id, offset] of [['manual-prev', -1], ['manual-next', 1]]) {
    $(id).addEventListener('click', () => { paper.selectedIndex += offset; choose({question:question.value,paper:paper.value}); });
  }
  page.addEventListener('change', renderPage);
  $('manual-reload').addEventListener('click', async () => {
    if (!dirty || await MisraWorkspace.confirm('Discard unsaved marks and reload this paper?')) {
      if (index) await loadPaper(); else await loadIndex();
    }
  });
  form.addEventListener('input', () => { dirty = true; updateTotal(); sync(); });
  form.addEventListener('keydown', event => {
    if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
      event.preventDefault();
      const button = $('manual-save-next').disabled ? $('manual-save') : $('manual-save-next');
      if (!button.disabled) form.requestSubmit(button);
    }
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!row || saving || !event.submitter || event.submitter.disabled) return;
    const advance = event.submitter.id === 'manual-save-next';
    const marks = Object.fromEntries([...$('manual-criteria').querySelectorAll('input, select')].map(input=>[input.name,input.value]));
    saving = true; sync(); error('');
    try {
      const saved = await MisraAPI.saveManualMark(exam,selection.question,selection.paper,{token:row.token,marks,notes:$('manual-notes').value});
      if (!saved?.manual_mark || saved.submission_id !== selection.paper || saved.question_id !== selection.question) throw Error('The saved mark could not be confirmed. Reload this paper before retrying.');
      dirty = false;
      if (advance) {
        paper.selectedIndex += 1; selection = {...selection,paper:paper.value};
        await loadPaper('Mark saved.');
      } else {
        row = saved; renderRubric(); $('manual-reload').hidden = true;
        say(`Mark saved. Paper ${paper.selectedIndex+1} of ${paper.options.length}.`);
      }
    } catch (failure) { error(failure.message); $('manual-reload').hidden = false; }
    finally { saving = false; sync(); }
  });

  async function loadIndex() {
    try {
      await MisraCurrentUser;
      if (!exam) { say('Open a grading workspace for an assessment to mark by question.'); return; }
      index = await MisraAPI.manualMarkingIndex(exam);
      if (!index.questions.length || !index.papers.length) { say('Add paper questions and upload student papers before marking.'); return; }
      question.innerHTML = index.questions.map(item=>`<option value="${esc(item.id)}">Question ${esc(item.number)}</option>`).join('');
      paper.innerHTML = index.papers.map((item,i)=>`<option value="${esc(item.id)}">${esc([item.number,item.name].filter(Boolean).join(' · ') || `Paper ${i+1}`)}</option>`).join('');
      if (index.questions.some(item=>item.id===params.get('question_id'))) question.value=params.get('question_id');
      if (index.papers.some(item=>item.id===params.get('submission_id'))) paper.value=params.get('submission_id');
      selection = {question:question.value,paper:paper.value};
      $('manual-toolbar').hidden = false;
      await loadPaper();
    } catch (failure) { say(failure.message); $('manual-reload').hidden = false; }
  }

  loadIndex();
})();
