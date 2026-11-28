(function(){
  'use strict';
  const routeScope=MisraWorkspace.page;
  const routes={setup:'setup',upload:'upload',papers:'grading',export:'results',insights:'feedback',activity:'activity'};
  function render(){const id=MisraWorkspace.currentURL().searchParams.get('exam_id');if(!id)return;for(const [key,route] of [['recorded-agreement','evaluation'],['resolve-identities','identities']]){const a=document.getElementById(key);if(a)a.href=route+'.html?exam_id='+encodeURIComponent(id);}
    const current=location.pathname.split('/').pop().replace('.html','');
    const active={extraction:'grading',feedback:'grading'}[current]||current;
    const steps=[['setup','Prepare exam','Questions & marking guide'],['upload','Upload papers','Student answers'],['grading','Grade & review','AI drafts & your decisions'],['results','Export grades','Check & download']];
    document.getElementById('native-exam-navigation').innerHTML=`<div class="exam-workflow-steps">${steps.map(([page,title,help],i)=>`<a href="${page}.html?exam_id=${encodeURIComponent(id)}" ${active===page?'aria-current="page"':''}><span class="exam-step-number" aria-hidden="true">${i+1}</span><span><strong>${title}</strong><small>${help}</small></span></a>`).join('')}</div><details class="exam-more-tools"><summary>More tools</summary><div>${[['extraction','Check extracted answers'],['feedback','Class feedback'],['reviews','Review flagged papers'],['activity','Background activity']].map(([page,title])=>`<a href="${page}.html?exam_id=${encodeURIComponent(id)}" ${current===page?'aria-current="page"':''}>${title}</a>`).join('')}</div></details>`;
    const switcher=document.getElementById('toggle-assessments');if(switcher)switcher.textContent='Switch exam';
  }

  render();routeScope.listen(window,'misra:assessment-loaded',render);
  if(['setup','upload','grading','results','feedback'].includes(window.MisraWorkspacePage)) {
    document.getElementById('assessment-index').hidden=true;
    document.getElementById('toggle-assessments').setAttribute('aria-expanded','false');
    document.querySelector('.ledger-layout').classList.add('index-hidden');
    const targets={'sources-link':'setup','upload-link':'upload','papers-tab':'grading','review-tab':'reviews','review-nav':'reviews','export-link':'results','insights-link':'feedback','activity-link':'activity'};
    routeScope.listen(document,'click',async e=>{const button=e.target.closest('button');if(!button)return;
      if(button.dataset.exam){e.preventDefault();e.stopImmediatePropagation();if(await window.MisraLedger?.canLeave(true)===false)return;location.href=location.pathname+'?'+new URLSearchParams({exam_id:button.dataset.exam});return;}
      const next=button.id==='next-action'?window.MisraLedger?.nextAction():null;
      const paper=button.dataset.openSavedPaper;
      const page=paper?(window.MisraLedger?.paperRoute(paper)||'grading'):button.hasAttribute('data-show-papers')?'grading':next?.kind==='paper'?(window.MisraLedger?.paperRoute(next.id)||'grading'):next?(routes[next.kind]||'grading'):targets[button.id];
      if(!page||page===window.MisraWorkspacePage)return;
      e.preventDefault();e.stopImmediatePropagation();if(await window.MisraLedger?.canLeave(true)===false)return;const exam=MisraWorkspace.currentURL().searchParams.get('exam_id');const query=new URLSearchParams({exam_id:exam||''});if(paper||next?.id)query.set('submission_id',paper||next.id);location.href=page+'.html?'+query;},true);
    const tab=document.querySelector('.task-tabs');tab.hidden=true;
  }
})();
