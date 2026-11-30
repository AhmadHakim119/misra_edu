/* MISRA assistant: helps the instructor find their way around. It only returns links and explanations.
   It never grades, approves, edits, uploads, pauses or deletes anything, and it never reads paper or answer text.
   Only the typed question, the page name and the exam/paper ids are sent to the backend hook. */
(function (root) {
  'use strict';
  if (root.MisraAssistant) return;

  const ROUTES = {
    dashboard: 'Dashboard', assessments: 'Exams', setup: 'Prepare exam', upload: 'Upload papers', extraction: 'Check extraction',
    grading: 'Grade & review', results: 'Export grades', feedback: 'Class feedback', reviews: 'Review queue', activity: 'Activity',
    'course-library': 'Course library', account: 'Settings', history: 'History'
  };
  const HIDDEN_ON = new Set(['login', 'forgot-password', 'reset-password', 'landing', 'index-public', '']);
  const appRoot = (() => { try { return new URL('./', document.currentScript?.src || location.href); } catch (_) { return new URL('./', location.href); } })();

  const current = () => {
    const url = new URL(location.href);
    const route = url.pathname.split('/').pop().replace(/\.html$/, '');
    return {route, exam: url.searchParams.get('exam_id') || '', paper: url.searchParams.get('submission_id') || url.searchParams.get('id') || ''};
  };
  function href(route, ctx, extra = {}) {
    const url = new URL(`${route}.html`, appRoot);
    if (ctx.exam && ['setup', 'upload', 'grading', 'results', 'feedback'].includes(route)) url.searchParams.set('exam_id', ctx.exam);
    for (const [k, v] of Object.entries(extra)) if (v) url.searchParams.set(k, v);
    return url.pathname + url.search;
  }

  // ---- what to do next, from where the instructor is ----
  function nextStep(ctx) {
    const hasExam = Boolean(ctx.exam);
    switch (ctx.route) {
      case 'dashboard': return hasExam ? {title: 'Continue this exam', text: 'Open the exam setup, then upload papers.', route: 'setup'} : {title: 'Open or create an exam', text: 'Everything starts from an exam and its marking guide.', route: 'assessments'};
      case 'assessments': return {title: 'Pick an exam to prepare', text: 'Open an exam, or create one from your question paper.', route: 'assessments'};
      case 'setup': return {title: 'Check the AI rubric, then approve it', text: 'Look at the AI rubric check for duplicate questions and thin criteria. When the guide is approved, upload papers.', route: hasExam ? 'upload' : 'assessments'};
      case 'upload': return {title: 'After upload, check the mapping', text: 'Open each paper’s extraction and look for answers flagged as possibly under the wrong question.', route: hasExam ? 'grading' : 'assessments'};
      case 'extraction': return {title: 'Fix flagged mappings, then grade', text: 'Move any answer that sits under the wrong question and save. Then continue to grading.', route: 'grading', exam: true};
      case 'grading': return {title: 'Start with answers marked “Check”', text: 'Read the AI check summary first. It lists only what needs you.', route: 'reviews'};
      case 'reviews': return {title: 'Work through the review queue', text: 'Approve or adjust each proposed grade. Export when done.', route: hasExam ? 'results' : 'dashboard'};
      case 'results': return {title: 'Export the final grades', text: 'Check the readiness notes, then download.', route: 'results'};
      case 'activity': return {title: 'Leave running work alone', text: 'Pausing and stopping finish at a safe checkpoint. Use Undo right after clicking if you change your mind. Do not start the same work again.', route: 'activity'};
      default: return {title: 'Go to your dashboard', text: 'See exams, papers and anything that needs review.', route: 'dashboard'};
    }
  }

  // ---- local guide (used when the AI endpoint is unavailable). Keyword routing only: it is not AI. ----
  const INTENTS = [
    {words: ['create exam', 'new exam', 'new quiz', 'start an exam', 'إنشاء امتحان', 'امتحان جديد'], route: 'assessments', reply: 'Exams is where you create an exam from a question paper or from scratch.'},
    {words: ['rubric', 'marking guide', 'answer key', 'criteria', 'question paper', 'setup', 'prepare', 'دليل التصحيح', 'معايير'], route: 'setup', reply: 'Prepare exam holds the questions, answer keys and the AI rubric. The AI rubric check lists duplicate questions, text pasted into the wrong question and vague criteria. Fix those, then approve.'},
    {words: ['upload', 'scan', 'papers', 'student papers', 'رفع', 'أوراق'], route: 'upload', reply: 'Upload papers takes scanned student answers. After upload, check extraction before grading.'},
    {words: ['extraction', 'mapped', 'mapping', 'wrong question', 'ocr', 'handwriting', 'التعرف', 'ربط'], route: 'extraction', reply: 'Check extraction shows what the AI read and which question each answer was mapped to. Entries marked “Check mapping” may sit under the wrong question. Choose “Belongs to” and save to move one.'},
    {words: ['grade', 'grading', 'review grade', 'accept', 'adjust', 'تصحيح', 'درجة'], route: 'grading', reply: 'Grade & review shows the AI proposal beside the student work. Criteria marked “Check” need your attention first.'},
    {words: ['review queue', 'needs review', 'flagged', 'مراجعة'], route: 'reviews', reply: 'The review queue lists answers the AI flagged across your exams.'},
    {words: ['export', 'download', 'results', 'csv', 'تصدير', 'النتائج'], route: 'results', reply: 'Export grades checks readiness and downloads the final marks.'},
    {words: ['pause', 'pausing', 'cancel', 'stop', 'stuck', 'activity', 'running', 'background', 'إيقاف', 'إلغاء'], route: 'activity', reply: 'Activity shows background work. Pause, stop and cancel have a few seconds of Undo before anything is sent. A job that stays on “Pausing” is waiting for a safe checkpoint; it keeps your saved work, and starting the same work again can duplicate it.'},
    {words: ['course', 'library', 'book', 'chapter', 'material', 'المقرر', 'مكتبة'], route: 'course-library', reply: 'Course library holds books and chapters the AI can cite when grading.'},
    {words: ['settings', 'language', 'password', 'ai service', 'provider', 'model', 'الإعدادات', 'اللغة'], route: 'account', reply: 'Settings has your account, language, marking preferences and AI services.'},
    {words: ['dashboard', 'home', 'overview', 'الرئيسية'], route: 'dashboard', reply: 'The dashboard summarises your exams, paper progress and review concerns.'}
  ];
  function localAnswer(question, ctx) {
    const q = question.toLowerCase();
    let best = null, bestScore = 0;
    for (const intent of INTENTS) {
      const score = intent.words.reduce((n, w) => n + (q.includes(w) ? w.length : 0), 0);
      if (score > bestScore) { best = intent; bestScore = score; }
    }
    if (!best) return {reply: 'I could not match that to a page. Try words like “upload”, “rubric”, “extraction”, “grade”, “export” or “pause”.', actions: [{label: 'Dashboard', href: href('dashboard', ctx)}], source: 'guide'};
    return {reply: best.reply, actions: [{label: ROUTES[best.route] || best.route, href: href(best.route, ctx)}], source: 'guide'};
  }

  // Only same-origin app pages are ever offered as links, whatever the backend returns.
  function safeActions(actions) {
    const out = [];
    for (const a of Array.isArray(actions) ? actions.slice(0, 4) : []) {
      try {
        const url = new URL(String(a.href), appRoot);
        const file = url.pathname.split('/').pop().replace(/\.html$/, '');
        if (url.origin === location.origin && url.pathname.startsWith(appRoot.pathname) && Object.hasOwn(ROUTES, file)) out.push({label: String(a.label || ROUTES[file]).slice(0, 60), href: url.pathname + url.search});
      } catch (_) { /* ignore malformed link */ }
    }
    return out;
  }

  async function ask(question, ctx) {
    // Backend contract (see CODEX_NOTES.md): POST /assistant/navigate {question, route, exam_id, submission_id, locale}
    // -> {reply: string, actions: [{label, href}]}. 404/501/network error falls back to the local guide.
    try {
      const base = (root.MISRA_API_BASE || `${location.origin}/api`).replace(/\/$/, '');
      const cookie = document.cookie.split('; ').find(c => c.startsWith('misra_csrf='));
      let profile = 'local_qwen_all_v1';
      try { const saved = localStorage.getItem('misra.inference-profile.v1'); if (saved === 'configured') profile = saved; } catch (_) { /* default profile */ }
      const response = await fetch(`${base}/assistant/navigate`, {
        method: 'POST', credentials: 'include', cache: 'no-store', signal: AbortSignal.timeout(12000),
        headers: {'Content-Type': 'application/json', 'X-Misra-Inference-Profile': profile, 'X-CSRF-Token': cookie ? decodeURIComponent(cookie.split('=')[1]) : ''},
        body: JSON.stringify({question: question.slice(0, 500), route: ctx.route, exam_id: ctx.exam || null, submission_id: ctx.paper || null, locale: document.documentElement.lang || 'en'})
      });
      if (!response.ok) throw Error(String(response.status));
      const data = await response.json();
      if (typeof data?.reply !== 'string') throw Error('shape');
      return {reply: data.reply.slice(0, 1200), actions: safeActions(data.actions), source: 'ai'};
    } catch (_) {
      return localAnswer(question, ctx);
    }
  }

  // ---- UI ----
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const SPARK = '<svg class="ai-spark" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M8 1l1.6 4.4L14 7l-4.4 1.6L8 13l-1.6-4.4L2 7l4.4-1.6z" fill="currentColor"/></svg>';
  let launch, panel, replyBox, links, nextBox, titleEl;

  function paint() {
    const ctx = current(), step = nextStep(ctx);
    titleEl.textContent = ROUTES[ctx.route] ? `You are in: ${ROUTES[ctx.route]}` : 'How can I help?';
    nextBox.innerHTML = `<strong>${esc(step.title)}</strong><span>${esc(step.text)}</span>`;
    nextBox.href = href(step.route, ctx);
    const wanted = ['dashboard', 'assessments', 'setup', 'upload', 'grading', 'reviews', 'activity', 'results'].filter(r => r !== ctx.route);
    links.innerHTML = wanted.map(r => `<li><a href="${esc(href(r, ctx))}">${esc(ROUTES[r])}</a></li>`).join('');
  }
  function show(open) {
    panel.hidden = !open;
    launch.setAttribute('aria-expanded', String(open));
    if (open) { paint(); panel.querySelector('input').focus(); } else launch.focus();
  }
  function mount() {
    const ctx = current();
    if (HIDDEN_ON.has(ctx.route) || !document.body.classList.contains('workspace-app') || document.getElementById('ai-assistant')) return;
    const wrap = document.createElement('div');
    wrap.id = 'ai-assistant';
    wrap.innerHTML = `<button type="button" class="ai-assistant-launch" aria-expanded="false" aria-controls="ai-assistant-panel" title="Ctrl/⌘ K">${SPARK}<span>Ask MISRA</span></button>
      <section id="ai-assistant-panel" class="ai-assistant-panel" role="dialog" aria-labelledby="ai-assistant-title" hidden>
        <header><span class="ai-badge">${SPARK}<span>AI assistant</span></span><button type="button" data-close aria-label="Close assistant">Close</button></header>
        <h2 id="ai-assistant-title"></h2>
        <p class="muted">I help you find the right page and explain what to do next. I never change grades, rubrics or files.</p>
        <a class="ai-assistant-next"></a>
        <ul class="ai-assistant-links"></ul>
        <form class="ai-assistant-form"><label class="visually-hidden" for="ai-assistant-input">Ask where to go or what to do</label><input id="ai-assistant-input" type="text" maxlength="500" autocomplete="off" placeholder="e.g. my pause is stuck"><button type="submit" class="primary">Ask</button></form>
        <div class="ai-assistant-reply" role="status" aria-live="polite" hidden></div>
      </section>`;
    document.body.append(wrap);
    launch = wrap.querySelector('.ai-assistant-launch'); panel = wrap.querySelector('.ai-assistant-panel');
    replyBox = wrap.querySelector('.ai-assistant-reply'); links = wrap.querySelector('.ai-assistant-links');
    nextBox = wrap.querySelector('.ai-assistant-next'); titleEl = wrap.querySelector('#ai-assistant-title');
    launch.addEventListener('click', () => show(panel.hidden));
    wrap.querySelector('[data-close]').addEventListener('click', () => show(false));
    panel.addEventListener('keydown', e => { if (e.key === 'Escape') show(false); });
    panel.addEventListener('click', e => { if (e.target.closest('a')) panel.hidden = true, launch.setAttribute('aria-expanded', 'false'); });
    wrap.querySelector('form').addEventListener('submit', async e => {
      e.preventDefault();
      const input = e.target.querySelector('input'), question = input.value.trim();
      if (!question) return;
      const button = e.target.querySelector('button'); button.disabled = true;
      replyBox.hidden = false; replyBox.textContent = 'Thinking…';
      const answer = await ask(question, current());
      replyBox.innerHTML = `<p dir="auto">${esc(answer.reply)}</p>${answer.actions.length ? `<ul class="ai-assistant-links">${answer.actions.map(a => `<li><a href="${esc(a.href)}">${esc(a.label)}</a></li>`).join('')}</ul>` : ''}<p class="ai-assistant-source">${answer.source === 'ai' ? 'AI answer' : 'Built-in guide (the AI assistant is not connected, so this is a keyword match, not AI)'}</p>`;
      button.disabled = false;
    });
    document.addEventListener('keydown', e => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); show(panel.hidden); } });
    root.navigation?.addEventListener('navigatesuccess', () => { if (!panel.hidden) paint(); });
  }

  root.MisraAssistant = {nextStep, localAnswer, safeActions, current, mount};
  if (typeof document !== 'undefined') {
    const go = () => setTimeout(mount, 0);
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go); else go();
  }
  if (typeof module !== 'undefined') module.exports = root.MisraAssistant;
})(typeof window !== 'undefined' ? window : globalThis);
