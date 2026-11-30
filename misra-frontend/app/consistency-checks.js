/* Deterministic checks that point the instructor at likely mapping and rubric problems.
   They compare saved text only. They never edit, move, approve or grade anything, and they cannot
   prove that a criterion is academically right: every finding is a "please look" prompt. */
(function (root) {
  'use strict';
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const STOP = new Set('the and for with that this from are was were has have had not but you your they their its into than then them what when where which who whom will would can could should may might one two also any all each both such only more most some other about over under between after before while these those there here been being does did doing done use used using give explain describe list state show real example'.split(' '));
  const GENERIC = new Set('correct correctly good clear clearly appropriate appropriately relevant valid answer student explanation explains identifies identify mention mentions provides provide states state demonstrates shows show understanding reasonable reasoned justified justification'.split(' '));
  const tokens = text => String(text || '').toLowerCase().replace(/[^\p{L}\p{N}\s]/gu, ' ').split(/\s+/).filter(Boolean);
  const content = text => tokens(text).filter(w => w.length >= 4 && !STOP.has(w));
  const set = arr => new Set(arr);
  function jaccard(a, b) {
    if (!a.size || !b.size) return 0;
    let both = 0;
    for (const x of a) if (b.has(x)) both++;
    return both / (a.size + b.size - both);
  }
  function shingles(text, n = 3) {
    const t = tokens(text);
    if (t.length <= n) return set([t.join(' ')]);
    const out = new Set();
    for (let i = 0; i <= t.length - n; i++) out.add(t.slice(i, i + n).join(' '));
    return out;
  }
  const similarity = (a, b) => jaccard(shingles(a), shingles(b));
  const label = q => `Question ${q.number}`;

  // ---------- accept the shapes the API may return ----------
  function normalizeQuestion(q) {
    const criteria = q.criteria || q.rubric?.criteria || q.rubric_criteria || [];
    const key = q.answer_key || {};
    return {
      id: String(q.question_id ?? q.id ?? q.question?.id ?? ''),
      number: String(q.question_number ?? q.number ?? q.question?.question_number ?? ''),
      text: String(q.question_text ?? q.text ?? q.question?.question_text ?? ''),
      max: Number(q.max_score ?? q.max_points ?? q.question?.max_score) || null,
      key: String(key.reference_text ?? key.text ?? q.reference_text ?? q.reference_answer ?? ''),
      criteria: (Array.isArray(criteria) ? criteria : []).map((c, i) => ({
        id: String(c.id ?? c.criterion_id ?? i),
        text: [c.title, c.description].filter(Boolean).join(' — ') || String(c.text ?? ''),
        points: Number(c.max_points ?? c.points ?? c.marks) || 0
      }))
    };
  }

  // ---------- question-level checks ----------
  function checkQuestions(rawQuestions) {
    const qs = (rawQuestions || []).map(normalizeQuestion).filter(q => q.id || q.number);
    const issues = [];
    const numbers = new Map();
    for (const q of qs) { const list = numbers.get(q.number) || []; list.push(q); numbers.set(q.number, list); }
    for (const [number, list] of numbers) {
      if (number && list.length > 1) issues.push({code: 'same-number', severity: 'warn', ids: list.map(q => q.id), message: `${list.length} questions are numbered ${number}. One of them may be a duplicate.`});
    }
    for (let i = 0; i < qs.length; i++) {
      for (let j = i + 1; j < qs.length; j++) {
        const a = qs[i], b = qs[j];
        if (a.text.trim().length < 15 || b.text.trim().length < 15) continue;
        const score = similarity(a.text, b.text);
        if (score >= 0.85) issues.push({code: 'duplicate', severity: 'warn', ids: [a.id, b.id], message: `${label(a)} and ${label(b)} have ${score >= 0.98 ? 'identical' : 'almost identical'} wording. Keep one, or make the difference obvious.`});
      }
    }
    // Text that starts another question inside this one ("... 3. Explain ..." pasted into question 2).
    const known = new Set(qs.map(q => q.number).filter(Boolean));
    for (const q of qs) {
      const body = q.text.replace(/\s+/g, ' ');
      const seen = new Set();
      const byNumber = new Map(qs.map(x => [x.number, x]));
      const markers = [...body.matchAll(/(?:^|[\s.;:])(?:Q(?:uestion)?\.?\s*)(\d{1,3})\s*[).:\-–]/gi)].map(m => ({m, explicit: true}))
        .concat([...body.matchAll(/(?:^|[.?!]\s+)(\d{1,3})[.)]\s+(?=[A-Z\p{L}])/gu)].map(m => ({m, explicit: false})));
      for (const {m, explicit} of markers) {
        const n = m[1], at = m.index + (m[0].length - m[0].trimStart().length);
        if (n === q.number || !known.has(n) || seen.has(n) || at <= 12) continue;
        // A bare "3." could be a numbered sub-list, so it only counts when what follows reads like that question.
        if (!explicit && jaccard(set(content(body.slice(at, at + 140))), set(content(byNumber.get(n)?.text.slice(0, 140)))) < 0.3) continue;
        seen.add(n);
        issues.push({code: 'bleed-marker', severity: 'warn', ids: [q.id], message: `${label(q)} contains “${body.slice(at, at + 28).trim()}…”, which looks like the start of Question ${n}. Part of one question may have been pasted into another.`});
      }
      for (const other of qs) {
        if (other === q || other.text.length < 40) continue;
        const lead = other.text.replace(/\s+/g, ' ').slice(0, 60);
        if (body.length > lead.length + 20 && body.toLowerCase().includes(lead.toLowerCase().trim()) && similarity(q.text, other.text) < 0.85) {
          issues.push({code: 'bleed-text', severity: 'warn', ids: [q.id, other.id], message: `${label(q)} contains the opening of ${label(other)}. Check where each question should end.`});
        }
      }
    }
    return {questions: qs, issues};
  }

  // ---------- rubric quality ----------
  function checkRubric(rawQuestion, allQuestions) {
    const q = normalizeQuestion(rawQuestion), issues = [];
    const add = (code, message, severity = 'warn') => issues.push({code, severity, ids: [q.id], message});
    if (!q.criteria.length) return issues;
    const total = q.criteria.reduce((sum, c) => sum + c.points, 0);
    if (q.max && Math.abs(total - q.max) > 0.001) add('points', `${label(q)} criteria add up to ${+total.toFixed(2)} but the question is worth ${q.max}.`);
    const own = set(content(q.text));
    q.criteria.forEach((c, i) => {
      const words = content(c.text);
      const specific = words.filter(w => !GENERIC.has(w));
      if (words.length < 3 || specific.length < 2) add('vague', `${label(q)}, criterion ${i + 1} is too generic to mark consistently: “${c.text.slice(0, 70)}”. Name the specific idea, step or value that earns the mark.`);
      if (jaccard(set(words), own) >= 0.8 && words.length > 4) add('restates', `${label(q)}, criterion ${i + 1} mostly repeats the question instead of saying what a correct answer contains.`, 'info');
    });
    for (let i = 0; i < q.criteria.length; i++) for (let j = i + 1; j < q.criteria.length; j++) {
      if (jaccard(set(content(q.criteria[i].text)), set(content(q.criteria[j].text))) >= 0.7) add('duplicate-criteria', `${label(q)}, criteria ${i + 1} and ${j + 1} say nearly the same thing, so the same idea could be credited twice.`);
    }
    const keyTerms = [...set(content(q.key))];
    if (keyTerms.length >= 6) {
      const covered = set(q.criteria.flatMap(c => content(c.text)));
      const hit = keyTerms.filter(t => covered.has(t)).length / keyTerms.length;
      if (hit < 0.35) add('coverage', `${label(q)}: the criteria use only ${Math.round(hit * 100)}% of the distinctive wording in the answer key. Check that each key point has a criterion.`);
    } else if (!q.key.trim()) add('no-key', `${label(q)} has criteria but no answer key text, so the AI has nothing to compare the student against.`, 'info');
    for (const other of allQuestions || []) {
      const o = normalizeQuestion(other);
      if (!o.id || o.id === q.id || o.text.length < 20) continue;
      const mine = set(content(q.text)), theirs = set(content(o.text));
      const crit = set(q.criteria.flatMap(c => content(c.text)));
      const toMine = jaccard(crit, mine), toOther = jaccard(crit, theirs);
      if (toOther >= 0.2 && toOther > toMine * 2) add('other-question', `${label(q)} criteria read more like ${label(o)}. They may have been attached to the wrong question.`);
    }
    return issues;
  }

  // ---------- extraction mapping ----------
  const fragmentText = s => String(s?.area_revision?.text ?? s?.extracted_text ?? '');
  function checkExtraction(report) {
    const rows = (report?.questions || []).map((row, index) => ({
      index, id: String(row.question?.id ?? ''), number: String(row.question?.question_number ?? ''), text: String(row.question?.question_text ?? ''),
      sources: (row.sources || []).map(s => ({id: String(s.id), page: Number(s.page_index), text: fragmentText(s)}))
    }));
    const flags = new Map();
    const flag = (source, row, issue) => { const list = flags.get(source.id) || []; list.push({...issue, sourceId: source.id, from: row.id}); flags.set(source.id, list); };
    const numbers = new Set(rows.map(r => r.number));
    const termSets = new Map(rows.map(r => [r.id, set(content(r.text))]));
    for (const row of rows) for (const s of row.sources) {
      // 1. The student wrote a different question number at the start of this fragment.
      const lead = s.text.trim().match(/^(?:Q(?:uestion)?\.?\s*)?(\d{1,3})\s*[).:\-–]/i);
      if (lead && lead[1] !== row.number && numbers.has(lead[1])) {
        const target = rows.find(r => r.number === lead[1]);
        flag(s, row, {code: 'label', target: target.id, message: `This text starts with “${lead[1]}” but is mapped to Question ${row.number}. It may belong to Question ${lead[1]}.`});
      }
      // 2. Page order: answers normally follow question order. A fragment far outside its neighbours is suspicious.
      const earlier = rows.filter(r => r.index < row.index).flatMap(r => r.sources.map(x => x.page));
      const later = rows.filter(r => r.index > row.index).flatMap(r => r.sources.map(x => x.page));
      const lo = earlier.length ? Math.max(...earlier) : -Infinity, hi = later.length ? Math.min(...later) : Infinity;
      if (Number.isFinite(s.page) && (s.page > hi + 0 && later.length && s.page - hi >= 1 && row.sources.some(o => o !== s && Math.abs(o.page - s.page) >= 2))) {
        const nearest = rows.filter(r => r.index > row.index && r.sources.some(x => x.page === hi))[0];
        flag(s, row, {code: 'order-after', target: null, message: `Page ${s.page + 1} comes after Question ${nearest?.number ?? 'later'}’s answer on page ${hi + 1}, but this is mapped to Question ${row.number} (also on page ${Math.min(...row.sources.map(x => x.page)) + 1}). Check the mapping.`});
      } else if (Number.isFinite(s.page) && earlier.length && s.page < lo && row.sources.some(o => o !== s && Math.abs(o.page - s.page) >= 2)) {
        flag(s, row, {code: 'order-before', target: null, message: `Page ${s.page + 1} comes before an earlier question’s answer on page ${lo + 1}. Check that it belongs to Question ${row.number}.`});
      }
      // 3. The wording matches another question much better than this one.
      const words = set(content(s.text));
      if (words.size >= 6) {
        const own = overlap(words, termSets.get(row.id));
        let best = null;
        for (const other of rows) { if (other === row) continue; const o = overlap(words, termSets.get(other.id)); if (!best || o > best.score) best = {score: o, row: other}; }
        if (best && best.score >= 0.2 && own < 0.08 && best.score >= own * 2.5 + 0.1) {
          flag(s, row, {code: 'content', target: best.row.id, message: `This text shares much more wording with Question ${best.row.number} than with Question ${row.number}. It may be mapped to the wrong question.`});
        }
      }
    }
    // 4. The same text assigned to two questions.
    const byText = new Map();
    for (const row of rows) for (const s of row.sources) {
      const key = s.text.replace(/\s+/g, ' ').trim().toLowerCase();
      if (key.length < 25) continue;
      const list = byText.get(key) || []; list.push({row, s}); byText.set(key, list);
    }
    for (const list of byText.values()) {
      if (new Set(list.map(x => x.row.id)).size > 1) for (const {row, s} of list) flag(s, row, {code: 'repeated', target: null, message: 'The same extracted text is mapped to more than one question. It can only be the answer to one of them.'});
    }
    return flags;
  }
  const overlap = (words, terms) => terms && terms.size ? [...terms].filter(t => words.has(t)).length / terms.size : 0;

  // ---------- rendering ----------
  const SPARK = '<svg class="ai-spark" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M8 1l1.6 4.4L14 7l-4.4 1.6L8 13l-1.6-4.4L2 7l4.4-1.6z" fill="currentColor"/></svg>';
  function renderGuidePanel(guideQuestions, makeLink) {
    const {questions, issues: qIssues} = checkQuestions(guideQuestions);
    const issues = qIssues.concat(...(guideQuestions || []).map(q => checkRubric(q, guideQuestions)));
    const names = new Map(questions.map(q => [q.id, q]));
    const rows = issues.map(i => {
      const first = names.get(i.ids[0]);
      const open = first && makeLink ? `<a class="ai-open" href="${esc(makeLink(first.id))}">Open Question ${esc(first.number)}</a>` : '';
      return `<li data-code="${esc(i.code)}"><span dir="auto">${esc(i.message)}</span>${open}</li>`;
    }).join('');
    if (!issues.length) return `<section id="ai-guide-check" class="ai-card" aria-label="AI rubric check"><header><span class="ai-badge">${SPARK}<span>AI rubric check</span></span><h3>No obvious mapping or rubric problems found</h3></header><p class="muted">This only compares the saved text. Read each criterion before you approve.</p></section>`;
    return `<section id="ai-guide-check" class="ai-card ai-card-attention" aria-label="AI rubric check"><header><span class="ai-badge">${SPARK}<span>AI rubric check</span></span><h3>${issues.length === 1 ? 'One thing to check before you approve' : `${issues.length} things to check before you approve`}</h3></header><ul class="ai-list">${rows}</ul><p class="muted ai-footnote">Automatic comparison of the saved text. It cannot tell whether a criterion is academically correct, and it changes nothing. Approval stays your decision.</p></section>`;
  }

  function decorateExtraction(report, makeLink) {
    const flags = checkExtraction(report);
    document.querySelectorAll('.map-warning, #map-warning-summary').forEach(el => el.remove());
    if (!flags.size) return flags;
    const numberOf = new Map((report.questions || []).map(r => [String(r.question.id), r.question.question_number]));
    for (const [sourceId, list] of flags) {
      const form = document.querySelector(`form[data-source="${CSS.escape(sourceId)}"]`);
      if (!form) continue;
      const box = document.createElement('div');
      box.className = 'map-warning';
      box.setAttribute('role', 'note');
      const target = list.find(f => f.target)?.target;
      box.innerHTML = `<span class="ai-badge">${SPARK}<span>Check mapping</span></span><div>${list.map(f => `<p dir="auto">${esc(f.message)}</p>`).join('')}${target ? `<button type="button" data-map-suggest="${esc(target)}">Select Question ${esc(numberOf.get(target))} in “Belongs to”</button>` : ''}</div>`;
      form.prepend(box);
    }
    const host = document.getElementById('coverage-host');
    if (host) {
      const sum = document.createElement('section');
      sum.id = 'map-warning-summary';
      sum.className = 'ai-card ai-card-attention';
      sum.setAttribute('aria-label', 'AI mapping check');
      sum.innerHTML = `<header><span class="ai-badge">${SPARK}<span>AI mapping check</span></span><h3>${flags.size === 1 ? 'One extracted answer may be mapped to the wrong question' : `${flags.size} extracted answers may be mapped to the wrong question`}</h3></header><p class="muted">Nothing was moved. Open each flagged entry, compare it with the original page, then choose “Belongs to” and save if it is wrong.</p>`;
      host.prepend(sum);
    }
    return flags;
  }

  // Selecting the suggested question only changes the form; saving stays an explicit action.
  if (typeof document !== 'undefined' && !root.__consistencyClick) {
    root.__consistencyClick = true;
    document.addEventListener('click', event => {
      const button = event.target.closest?.('[data-map-suggest]');
      if (!button) return;
      const form = button.closest('form[data-source]');
      const select = form?.querySelector('select[name=question_id]');
      if (!select || select.disabled) return;
      select.value = button.dataset.mapSuggest;
      select.dispatchEvent(new Event('input', {bubbles: true}));
      form.querySelector('button[type=submit]')?.focus();
    });
  }

  // ---------- wiring (capture responses; no behaviour change) ----------
  function wire() {
    const api = root.MisraAPI;
    if (!api || api.__consistencyWired) return;
    const wrap = (name, after) => {
      const original = api[name];
      if (typeof original !== 'function') return;
      api[name] = async (...args) => { const value = await original.apply(api, args); try { after(value, args); } catch (_) { /* advisory only */ } return value; };
    };
    wrap('extractionReview', report => setTimeout(() => document.getElementById('mapping-host') && decorateExtraction(report), 0));
    root.addEventListener('misra:extraction-rendered', () => { if (root.MisraConsistency.lastReport) decorateExtraction(root.MisraConsistency.lastReport); });
    wrap('extractionReview', report => { root.MisraConsistency.lastReport = report; });
    wrap('assessmentGuide', (value) => setTimeout(() => mountGuidePanel(value), 50));
    api.__consistencyWired = true;
  }
  function mountGuidePanel(value) {
    const outline = document.getElementById('guide-outline');
    if (!outline || !Array.isArray(value?.questions)) return;
    document.getElementById('ai-guide-check')?.remove();
    const examId = value.exam_id;
    const html = renderGuidePanel(value.questions, id => `setup.html?exam_id=${encodeURIComponent(examId)}&rubric_question=${encodeURIComponent(id)}`);
    const holder = document.createElement('div');
    holder.innerHTML = html;
    outline.before(holder.firstElementChild);
  }

  const api = {checkQuestions, checkRubric, checkExtraction, renderGuidePanel, similarity, jaccard, normalizeQuestion, decorateExtraction};
  root.MisraConsistency = Object.assign(root.MisraConsistency || {}, api);
  if (typeof document !== 'undefined') wire();
  if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
