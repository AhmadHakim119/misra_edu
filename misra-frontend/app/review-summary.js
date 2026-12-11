/* One consolidated AI review summary instead of the same concern repeated per criterion.
   Presentation only: saved review items, verifier output and marks are never changed. */
(function (root) {
  'use strict';
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const words = text => new Set(String(text || '').toLowerCase().replace(/[^\p{L}\p{N}\s]/gu, ' ').split(/\s+/).filter(w => w.length > 2));
  const jaccard = (a, b) => {
    if (!a.size || !b.size) return 0;
    let both = 0;
    for (const w of a) if (b.has(w)) both++;
    return both / (a.size + b.size - both);
  };
  const splitSentences = text => String(text || '').replace(/\s+/g, ' ').trim()
    .split(/(?<=[.!?])\s+(?=[A-Z0-9"'“(])/).map(s => s.trim()).filter(Boolean);
  // Sentences that point back at the review items already listed; they add nothing here.
  const isEcho = sentence => /^review check:/i.test(sentence);
  // Wording that means "this criterion is not confirmed" rather than a description of the answer.
  const CONCERN = /\b(does not|doesn['’]t|not (?:visibly|visible|supported|present|found|confirmed)|missing|cannot be confirmed|can not be confirmed|incomplete|contradict|conflict|illegible|unclear|no recommendation|absent)\b/i;
  const GENERIC = 'A saved check raised this concern.';

  function criterionLabel(id, definitions, scores) {
    const definition = (definitions || []).find(item => item.id === id);
    if (definition && (definition.title || definition.description)) return definition.title || definition.description;
    const index = (scores || []).findIndex(item => item.criterion_id === id);
    return index < 0 ? 'Recorded criterion' : `Criterion ${index + 1}`;
  }

  function summarize(answer, definitionsOverride) {
    const items = answer?.review_explanation?.items || [];
    const scores = Array.isArray(answer?.criteria_scores) ? answer.criteria_scores : [];
    const definitions = definitionsOverride || answer?.grading_raw_response?.grading_package?.rubric?.criteria || answer?.rubric_snapshot?.criteria || [];
    const verification = answer?.grading_raw_response?.verification;
    const total = Math.max(scores.length, new Set(items.map(i => i.criterion_id).filter(Boolean)).size, 1);
    const label = id => criterionLabel(id, definitions, scores);

    // 1. Verifier text per criterion: take the verifier's own explanation, else the "Verification requested review" item.
    const verifierText = new Map();
    for (const c of verification?.criteria || []) if (c?.criterion_id && c.explanation) verifierText.set(c.criterion_id, String(c.explanation));
    for (const item of items) {
      if (item.criterion_id && /^verification requested review/i.test(item.title || '') && !verifierText.has(item.criterion_id)) verifierText.set(item.criterion_id, String(item.reason || ''));
    }

    // 2. Cluster near-identical sentences across criteria; a sentence shared by 2+ criteria is stated once.
    const sentenceRows = [];
    for (const [id, text] of verifierText) {
      for (const sentence of splitSentences(text)) if (!isEcho(sentence)) sentenceRows.push({id, sentence, tokens: words(sentence)});
    }
    const clusters = [];
    for (const row of sentenceRows) {
      const home = clusters.find(c => jaccard(c.tokens, row.tokens) >= 0.5);
      if (home) { home.ids.add(row.id); home.members.push(row); } else clusters.push({tokens: row.tokens, text: row.sentence, ids: new Set([row.id]), members: [row]});
    }
    const CAVEAT = /\b(however|but|must be|should be|untrusted|unverified|cannot|can not|not (?:confirmed|verified))\b/i;
    const common = clusters.filter(c => c.ids.size >= 2 && verifierText.size >= 2 && (CONCERN.test(c.text) || CAVEAT.test(c.text)))
      .sort((a, b) => b.ids.size - a.ids.size)
      .map(c => ({text: c.text, count: c.ids.size, ids: [...c.ids]}));
    const commonRows = new Set(clusters.filter(c => c.ids.size >= 2 && verifierText.size >= 2).flatMap(c => c.members));

    // 3. What is left per criterion is specific. A concern-sounding sentence goes to the priority list.
    const priority = [], context = [];
    const priorityIds = new Set();
    for (const [id] of verifierText) {
      const own = sentenceRows.filter(r => r.id === id && !commonRows.has(r)).map(r => r.sentence);
      const concern = own.filter(s => CONCERN.test(s));
      if (concern.length) { priority.push({id, label: label(id), text: concern.join(' ')}); priorityIds.add(id); }
      const rest = own.filter(s => !CONCERN.test(s));
      if (rest.length) context.push({id, label: label(id), text: rest.join(' ')});
    }

    // 4. Group review items by kind. Broad kinds (most criteria) are collapsed to a count; narrow kinds are priority.
    const groups = new Map();
    for (const item of items) {
      const title = String(item.title || '').trim();
      if (!title || /^verification requested review/i.test(title)) continue;
      const entry = groups.get(title) || {title, ids: new Set(), reasons: new Set(), actions: new Set(), evidence: new Set(), whole: false};
      if (item.criterion_id) entry.ids.add(item.criterion_id); else entry.whole = true;
      if (item.reason && item.reason !== GENERIC) entry.reasons.add(String(item.reason));
      if (item.action) entry.actions.add(String(item.action));
      for (const type of root.MisraReview?.evidenceTypes(item) || []) entry.evidence.add(type);
      groups.set(title, entry);
    }
    const broadLimit = Math.max(2, Math.ceil(total * 0.5));
    const specific = [], broad = [];
    for (const g of groups.values()) {
      const record = {title: g.title, labels: [...g.ids].map(label), count: g.ids.size, whole: g.whole && !g.ids.size, reasons: [...g.reasons], actions: [...g.actions], evidence: [...g.evidence]};
      if (g.ids.size && g.ids.size < broadLimit) { record.ids = [...g.ids]; specific.push(record); } else broad.push(record);
    }
    // A criterion the verifier already explained is not listed a second time because a flag item also names it.
    const covered = new Set(priority.map(p => p.id));
    const specificOnly = specific.map(g => {
      const ids = g.ids.filter(id => !covered.has(id));
      return {...g, ids, labels: ids.map(label), count: ids.length};
    }).filter(g => g.ids.length);
    specificOnly.forEach(g => g.ids.forEach(id => priorityIds.add(id)));
    const wholeOnly = broad.filter(g => g.whole).length;

    const flagged = priorityIds.size;
    const needsReview = Boolean(answer?.needs_review) || verification?.status === 'needs_review' || items.length > 0;
    return {needsReview, total, priority, specific: specificOnly, broad, common, context, priorityIds, flagged,
      reviewed: answer?.review_explanation?.status === 'instructor_reviewed', summary: verification?.summary ? String(verification.summary) : ''};
  }

  const SPARK = '<svg class="ai-spark" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M8 1l1.6 4.4L14 7l-4.4 1.6L8 13l-1.6-4.4L2 7l4.4-1.6z" fill="currentColor"/></svg>';
  const badge = text => `<span class="ai-badge">${SPARK}<span data-i18n>${esc(text)}</span></span>`;

  function render(answer, definitionsOverride) {
    const s = summarize(answer, definitionsOverride);
    if (!s.needsReview) {
      return `<section class="ai-review ai-card" aria-label="AI review summary"><header>${badge('AI check')}<h3 data-i18n>No recorded issue</h3></header><p class="muted" data-i18n>The saved checks do not establish that the grade is correct. Read the criteria below.</p></section>`;
    }
    const headline = s.reviewed ? 'Recorded concerns · instructor reviewed'
      : s.flagged ? (s.flagged === 1 ? 'One thing needs your check' : `${s.flagged} things need your check`)
        : 'The AI asks you to look over this answer';
    const evidence = g => g.evidence.length ? `<span class="muted">${g.evidence.map(esc).join(' · ')}</span>` : '';
    const priorityRows = s.priority.map(p => `<li><strong dir="auto">${esc(p.label)}</strong><span dir="auto">${esc(p.text)}</span></li>`)
      .concat(s.specific.map(g => `<li><strong dir="auto">${esc(g.labels.join(', ') || g.title)}</strong><span dir="auto">${esc(g.title)}${g.reasons[0] ? ` · ${esc(g.reasons[0])}` : ''}</span>${evidence(g)}</li>`)).join('');
    const sharedNote = s.common.length
      ? `<p class="ai-shared"><strong data-i18n>Applies to ${s.total > 1 ? 'most criteria' : 'this answer'}:</strong> <span dir="auto">${esc(s.common[0].text)}</span></p>` : '';
    const broadRows = s.broad.map(g => `<li><strong dir="auto">${esc(g.title)}</strong><span class="muted">${g.whole ? 'Whole answer' : `${g.count} of ${s.total} criteria`}</span>${g.reasons[0] ? `<span dir="auto">${esc(g.reasons[0])}</span>` : ''}${g.actions[0] ? `<span class="ai-action" dir="auto">${esc(g.actions[0])}</span>` : ''}${evidence(g)}</li>`).join('');
    const contextRows = s.context.map(c => `<li><strong dir="auto">${esc(c.label)}</strong><span dir="auto">${esc(c.text)}</span></li>`).join('');
    const extraCommon = s.common.slice(1).map(c => `<li><span dir="auto">${esc(c.text)}</span><span class="muted">${c.count} criteria</span></li>`).join('');
    const more = broadRows || contextRows || extraCommon
      ? `<details class="ai-more"><summary data-i18n>Other checks and verifier notes</summary>${broadRows ? `<ul class="ai-list">${broadRows}</ul>` : ''}${extraCommon ? `<ul class="ai-list">${extraCommon}</ul>` : ''}${contextRows ? `<h4 data-i18n>Verifier notes by criterion</h4><ul class="ai-list">${contextRows}</ul>` : ''}</details>` : '';
    return `<section class="ai-review ai-card ai-card-attention" aria-label="AI review summary"><header>${badge('AI check')}<h3 data-i18n>${esc(headline)}</h3></header>${s.summary && !s.flagged ? `<p dir="auto">${esc(s.summary)}</p>` : ''}${priorityRows ? `<ul class="ai-list ai-priority">${priorityRows}</ul>` : ''}${sharedNote}${more}<p class="muted ai-footnote" data-i18n>AI confidence is uncalibrated. You make the final decision.</p></section>`;
  }

  const api = {summarize, render, badge, criterionLabel};
  root.MisraReviewSummary = api;
  // The grading page already calls MisraReview.render(answer); this swaps in the consolidated version.
  const install = () => { if (root.MisraReview) root.MisraReview.render = render; };
  install();
  if (typeof document !== 'undefined') document.addEventListener('DOMContentLoaded', install);
  if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
