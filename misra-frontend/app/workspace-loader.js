/* Mount the shared ledger content without replacing the workspace shell. */
MisraWorkspace.mounting = (async function () {
  'use strict';
  const page = MisraWorkspace.page;
  const route = document.body.dataset.workspacePage;
  const url = MisraWorkspace.currentURL();
  const manual = route === 'grading' && url.searchParams.get('view') === 'manual';
  if (route === 'dashboard' && !url.searchParams.has('exam_id')) {
    location.replace('dashboard.html');
    return;
  }

  const views = {setup: 'setup', upload: 'upload', grading: 'papers', results: 'export', feedback: 'insights'};
  window.MisraWorkspacePage = route;
  if (views[route] && !manual) {
    url.searchParams.set('view', views[route]);
    MisraWorkspace.replaceRoute(url);
  }

  async function templateDocument() {
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const response = await fetch(manual ? 'manual-marking-template.html' : 'workspace-template.html', {cache: 'no-store', signal: page.signal});
        if (!response.ok) throw Error('The workspace could not load. Reload to retry.');
        return new DOMParser().parseFromString(await response.text(), 'text/html');
      } catch (error) {
        if (page.signal.aborted || attempt) throw error;
        await new Promise(resolve => setTimeout(resolve, 200));
      }
    }
  }

  try {
    const template = (!manual && MisraWorkspace.preparedTemplate) || await templateDocument();
    if (page.signal.aborted) return;
    if (!template.body.querySelector('main')) throw Error('The workspace could not load. Reload to retry.');
    await MisraWorkspace.addStyles(template);
    if (page.signal.aborted) return;
    MisraWorkspace.replacePageContent(template, false);
    const nav = document.createElement('nav');
    nav.className = 'exam-navigation';
    nav.id = 'native-exam-navigation';
    nav.setAttribute('aria-label', 'Exam workflow');
    (document.querySelector('.ledger-layout') || document.querySelector('#workspace-content main')).prepend(nav);
    for (const script of template.head.querySelectorAll('script[src]')) {
      await MisraWorkspace.loadScript(script.getAttribute('src').split('?')[0], page);
    }
    await MisraWorkspace.loadScript('workspace-navigation.js', page);
    window.MisraLocale?.apply();
  } catch (error) {
    if (!page.signal.aborted) MisraWorkspace.showLoadError(error.message);
  }
})();
