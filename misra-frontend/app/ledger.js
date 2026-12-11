/* Parallel instructor ledger. Private drafts stay in memory; API records are authoritative. */
(function () {
  'use strict';
  const routeScope=MisraWorkspace.page;
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const number = value => value == null ? '—' : Number.isFinite(Number(value)) ? Number(value).toLocaleString(undefined,{maximumFractionDigits:2}) : '—';
  const score = answer => answer?.teacher_override_score ?? answer?.score ?? null;
  const active = new Set(['queued','processing','retrying','stopping','pausing','cancelling']);
  const params = MisraWorkspace.currentURL().searchParams;
  let exams = [], papers = [], jobs = [], examId = '', paperId = '', questionId = '', pageIndex = 0;
  let results = null, extraction = null, epoch = 0, paperEpoch = 0, locationEpoch = 0, timer = null,currentView='papers';
  let dirty = false, busy = false, reviewOnly = false, jobsUnavailable = false, selectedJobSignature = '', lastPaperMarkup = '';
  let paperRequest=0, jobRequest=0, paperListState='loading', paperJobLookupPending=false;
  let zoom = 100, nextAction={kind:'setup'}, setupReady=null,identityDirty=false,identityBusy=false;
  const gradingModes = {adaptive:'Adaptive',image_text_required:'Image + text required',text_only:'Text only',image_text:'Image + text required',pilot:'Pilot comparison',dual_mode_review:'Dual-mode review',text_only_with_random_audit:'Text only with random image audits'};
  let inputQuestion='', inputRequest=0, savedInput=null, inputPolicy=null;
  const inputDirty=()=>savedInput!==null && $('grading-input').value!==savedInput;
  const viewerHome = document.createComment('Original paper viewer home');
  $('paper-viewer').before(viewerHome);
  const excerpt = value => { const text=String(value || ''); return esc(text.length>360 ? `${text.slice(0,360)}…` : text); };
  const reasons = {valid_alternative:'Valid alternative',minor_notation:'Minor notation',method_credit:'Method credit',carried_forward_error:'Error carried forward',language_tolerance:'Language tolerance',rubric_issue:'Rubric issue',ocr_or_mapping_error:'OCR or mapping error',unsupported_deduction:'Unsupported deduction',evidence_citation_error:'Evidence citation error',other:'Other marking decision'};
  const currentRow = () => extraction?.questions?.find(r=>r.question.id===questionId);
  const currentAnswer = () => results?.answers?.find(a=>a.question_id===questionId);
  const currentLabel = () => results?.latest_review_labels?.find(l=>l.answer_id===currentAnswer()?.id&&(!l.grading_run_id||!currentAnswer()?.grading_raw_response?.grading_run_id||l.grading_run_id===currentAnswer()?.grading_raw_response?.grading_run_id));
  const regradeRequests=new Map();
  const hasHighlightDraft=()=>Boolean(window.MisraPaperHighlights?.hasUnsaved());
  routeScope.guard(
    ()=>busy || identityBusy || window.MisraLedgerWorkflows?.isBusy() || window.MisraLedgerExport?.isBusy(),
    ()=>dirty || identityDirty || inputDirty() || hasHighlightDraft() || window.MisraLedgerWorkflows?.hasUnsaved()
  );
  async function canLeave(workflow=false) { if (busy || identityBusy || window.MisraLedgerWorkflows?.isBusy() || window.MisraLedgerExport?.isBusy()) { showError('Wait for the current operation to finish.'); return false; } if(identityDirty && !await MisraWorkspace.confirm('Discard unsaved paper-identity changes?')) return false;if(dirty && !await MisraWorkspace.confirm('Discard unsaved instructor-grade changes?')) return false;if(inputDirty() && !await MisraWorkspace.confirm('Discard the unsaved grading input?'))return false;if(await window.MisraPaperHighlights?.canLeave()===false)return false; return !workflow || await window.MisraLedgerWorkflows?.canLeave()!==false; }
  function showError(message) { $('error').hidden=false; $('error').textContent=message; }
  function clearError() { $('error').hidden=true; $('error').textContent=''; }
  function uploadPendingInList() {
    return window.MisraLedgerWorkflows?.hasAcceptedUpload() || jobs.some(job=>job.exam_id===examId
      && ['ocr_submission','ocr_batch'].includes(job.job_type) && !['locate_answers','read_answer_area'].includes(job.operation)
      && (active.has(job.status) || job.id===params.get('job_id')));
  }
  function updateNextAction() {
    const running=jobs.find(j=>j.exam_id===examId && active.has(j.status));
    const review=papers.find(p=>paperState(p).kind==='warning' || paperState(p).kind==='failed');
    const grade=papers.find(p=>p.readiness?.bulk_grading_allowed && !p.grading_summary?.complete);
    let message,label;
    if(running) {message='Processing continues in the background. Check progress—do not upload again.';label='View progress';nextAction={kind:'activity'};}
    else if(setupReady===false) {message='Finish the approved marking definitions before uploading student papers.';label='Finish setup';nextAction={kind:'setup'};}
    else if(review) {message='A paper needs evidence or grade review. Start with the flagged work.';label='Review next paper';nextAction={kind:'paper',id:review.id};}
    else if(grade) {message='An extracted paper is ready for grading.';label='Open ready paper';nextAction={kind:'paper',id:grade.id};}
    else if(papers.length && papers.every(p=>p.grading_summary?.complete)) {message='Recorded marks are available. Check export eligibility and roster identities.';label='Check export';nextAction={kind:'export'};}
    else if(papers.length) {message='Open a saved paper to check its progress.';label='Open paper';nextAction={kind:'paper',id:papers[0].id};}
    else if(uploadPendingInList()) {message='Upload accepted. The paper list is updating.';label='View progress';nextAction={kind:'activity'};}
    else {message=setupReady===null ? 'Check the assessment definitions before uploading papers.' : 'Your marking definitions are ready. Upload student papers next.';label=setupReady===null ? 'Check setup' : 'Upload papers';nextAction={kind:setupReady===null ? 'setup' : 'upload'};}
    $('next-action-copy').textContent=message;$('next-action').textContent=label;$('next-action').disabled=!examId;
  }
  function syncURL() {
    const query = new URLSearchParams(); if (examId) query.set('exam_id',examId); if (paperId) query.set('submission_id',paperId); if (questionId) query.set('question_id',questionId);
    const manual=$('open-manual-marking');
    manual.hidden=!examId;
    manual.href=`grading.html?${new URLSearchParams({...Object.fromEntries(query),view:'manual'})}`;
    if(currentView!=='papers') query.set('view',currentView); const job=window.MisraLedgerWorkflows?.currentJobId();if(job) query.set('job_id',job);
    MisraWorkspace.replaceRoute(`${location.pathname}?${query}${location.hash}`);
  }
  function nativeLink(file, values={}) { const context=file==='submission'&&questionId?{question_id:questionId,...(currentRow()?.sources?.[0]?.id?{source_id:currentRow().sources[0].id}:{})}:{};return `${file==='submission'?'extraction':file==='grade-results'?'history':file}.html?${new URLSearchParams({exam_id:examId,...context,...values,submission_id:values.id||paperId})}`; }
  function renderAssessments() {
    const query = $('assessment-search').value.trim().toLowerCase();
    const visible = exams.filter(e=>`${e.title} ${e.course_code || ''}`.toLowerCase().includes(query));
    const activeEntry=$('assessment-list').contains(document.activeElement) ? document.activeElement.dataset.exam : null;
    $('assessment-list').innerHTML = visible.length ? visible.map(e=>`<button type="button" class="assessment-entry" data-exam="${esc(e.id)}" aria-current="${e.id===examId}"><strong>${esc(e.title)}</strong><small>${esc(e.course_code || 'Course')} · ${number(e.submission_count ?? 0)} <span data-i18n>${e.submission_count===1 ? 'paper' : 'papers'}</span></small></button>`).join('') : '<div class="empty"><p>No assessments match. Create or manage assessments in Exams.</p></div>';
    if(activeEntry) [...$('assessment-list').querySelectorAll('[data-exam]')].find(el=>el.dataset.exam===activeEntry)?.focus({preventScroll:true});
  }
  function paperState(p) {
    if (active.has(p.latest_ocr_job?.status)) return {label:'Processing…',kind:'processing'};
    if (active.has(p.latest_grading_job?.status)) return {label:'Processing…',kind:'processing'};
    if (p.latest_ocr_job?.status==='failed' || p.status==='error') return {label:'Extraction stopped',kind:'failed'};
    if (p.latest_grading_job?.status==='failed') return {label:'Grading couldn’t finish',kind:'failed'};
    if (p.latest_grading_job?.manual_marking_count && !p.grading_summary?.complete) return {label:'Manual marking needed',kind:'warning'};
    if (p.grading_summary?.review_count > 0) return {label:'Needs review',kind:'warning'};
    if (p.grading_summary?.complete) return {label:'Grading complete',kind:''};
    if (p.readiness?.bulk_grading_allowed) return {label:'Ready to grade',kind:''};
    return {label:'Check extraction',kind:'warning'};
  }
  function paperRoute(id){const paper=papers.find(p=>p.id===id),summary=paper?.grading_summary;return paper&&paper.status!=='graded'&&!paper.latest_grading_job&&!summary?.complete&&!summary?.graded_count&&!summary?.review_count?'extraction':'grading';}
  function renderPapers() {
    updateNextAction();
    renderGradingRun();
    const query = $('paper-search').value.trim().toLowerCase();
    const visible = papers.filter(p=>`${p.extracted_student_name || ''} ${p.extracted_student_number || ''} ${p.id}`.toLowerCase().includes(query) && (!reviewOnly || paperState(p).kind==='warning' || paperState(p).kind==='failed'));
    $('papers-title').textContent = reviewOnly ? 'Papers needing attention' : 'Student papers';
    if (!visible.length) {
      const waiting=!papers.length && uploadPendingInList();
      const unknownUpload=jobsUnavailable && Boolean(params.get('job_id'));
      const message=papers.length ? 'No papers match this view. Clear the search or return to Papers.'
        : waiting ? 'Upload accepted. The paper list is updating.'
        : paperListState==='loading' || paperJobLookupPending ? 'Loading student papers…'
        : unknownUpload ? 'Could not check upload progress.'
        : paperListState==='unavailable' ? 'Could not load student papers.'
        : 'No student papers yet. Approve your sources and marking guide, then upload papers.';
      const refresh=waiting || (!papers.length && (unknownUpload || paperListState==='unavailable'));
      writePaperMarkup(`<div class="empty"><p role="status" data-i18n>${message}</p>${refresh ? '<button type="button" data-refresh-papers>Refresh papers</button>' : ''}</div>`); return;
    }
    const markup=`<table class="paper-table"><thead><tr><th scope="col">Student</th><th scope="col">Status</th><th scope="col">Recorded grade</th><th scope="col">Next action</th></tr></thead><tbody>${visible.map(p=> {
      const state=paperState(p), summary=p.grading_summary;
      const label=state.kind==='processing' ? 'View progress' : p.latest_grading_job?.manual_marking_count && !summary?.complete ? 'Open paper' : summary?.review_count ? 'Review grade' : summary?.complete ? 'View results' : summary?.graded_count ? 'Continue grading' : 'Check extraction';
      return `<tr class="${p.id===paperId ? 'selected' : ''}"><td><strong>${esc(p.extracted_student_name || 'Name missing')}</strong><small class="muted"><br>${esc(p.extracted_student_number || 'Student number missing')}</small></td><td><span class="status ${state.kind}" data-i18n>${esc(state.label)}</span><small class="muted"><br>${number(p.page_count)} pages${summary && !summary.complete && summary.graded_count ? ` · ${summary.graded_count}/${summary.expected_count} graded` : ''}</small></td><td class="score">${summary?.recorded_score != null ? `${number(summary.recorded_score)} / ${number(summary.max_score)}` : '—'}</td><td><button type="button" data-paper="${esc(p.id)}" class="${p.id===paperId ? 'primary' : ''}">${label}</button> <button type="button" data-remove-paper="${esc(p.id)}" aria-label="Remove this student paper">Remove paper</button></td></tr>`;
    }).join('')}</tbody></table>`;
    writePaperMarkup(markup);
  }
  function writePaperMarkup(markup) {
    if(markup===lastPaperMarkup) return;
    const focus=$('paper-list').contains(document.activeElement) ? document.activeElement.dataset.paper : null;
    lastPaperMarkup=markup; $('paper-list').innerHTML=markup;
    if(focus) [...$('paper-list').querySelectorAll('[data-paper]')].find(el=>el.dataset.paper===focus)?.focus({preventScroll:true});
  }
  function renderJobs() {
    const relevant = jobs.filter(j=>j.exam_id===examId);
    $('background-activity').innerHTML = `${jobsUnavailable ? '<div class="notice">Progress connection interrupted. Jobs may still be running; do not upload again. <button type="button" data-reconnect>Reconnect progress</button></div>' : ''}${!relevant.length ? '<p>No recent activity for this assessment.</p>' : ''}${relevant.map(j=>`<div class="job-row"><strong>${esc(MisraJobStatus.task(j))}</strong> · <span data-i18n>${esc(MisraJobStatus.title(j))}</span>${active.has(j.status) ? `<progress max="100" value="${Math.min(100,Math.max(0,Number(j.progress_percent)||0))}" aria-label="${esc(j.job_type)} progress"></progress>` : ''}<p data-i18n>${esc(MisraJobStatus.message(j))}</p>${MisraJobStatus.details(j,esc)}${j.status==='failed' && !MisraJobStatus.needsVision(j) ? `<button type="button" data-retry="${esc(j.id)}">Retry safely</button>` : ''}${j.submission_id ? `<button type="button" data-open-saved-paper="${esc(j.submission_id)}">Open paper</button>` : ''}</div>`).join('')}`;
    updateNextAction();
    renderGradingRun();
  }
  async function loadJobs() {
    const current=epoch, request=++jobRequest;
    try { const response=await MisraAPI.workspaceJobs(20); if(current!==epoch || request!==jobRequest) return; if (!Array.isArray(response?.items)) throw new Error('Incomplete job response'); jobs=response.items; jobsUnavailable=false; }
    catch (_) { if(current!==epoch || request!==jobRequest) return;jobsUnavailable=true; }
    paperJobLookupPending=false;
    renderJobs();
    if(!papers.length)renderPapers();
  }
  async function chooseExam(id, {initial=false}={}) {
    if (!initial && !await canLeave(true)) return;
    const exam=exams.find(e=>e.id===id); if (!exam) return;
    const current=++epoch; ++paperEpoch; ++locationEpoch; routeScope.cancelTimer(timer);
    examId=id; paperId=questionId=''; papers=[];jobs=[];paperListState='loading';paperJobLookupPending=initial&&params.has('job_id');setupReady=null;results=extraction=null; dirty=identityDirty=false; pageIndex=0; lastPaperMarkup=selectedJobSignature=''; clearError(); renderAssessments();updateNextAction();
    $('exam-title').textContent=exam.title; $('exam-context').textContent=[exam.course_code,exam.course_title].filter(Boolean).join(' · ') || 'Assessment workspace';
    window.MisraLedgerExport?.loadExam(exam);
    window.MisraLedgerWorkflows?.loadExam(exam); setView('papers');
    $('upload-link').disabled=false; $('sources-link').disabled=false;$('export-link').disabled=false;$('paper-picker').open=true;$('selected-paper-copy').hidden=true;
    $('paper-list').innerHTML='<div class="empty" role="status">Loading student papers…</div>';
    $('question-detail').innerHTML='<div class="empty"><p>Select a paper to inspect its evidence and decisions.</p></div>'; resetEvidence();
    try {
      await refreshPapers(); if (current!==epoch) return;
      const wanted=initial ? params.get('submission_id') : null;
      const selected=papers.find(p=>p.id===wanted);
      if (selected) await choosePaper(selected.id,{initial,unguarded:true}); else syncURL();
    } catch (error) { if (current===epoch && paperListState!=='unavailable') showError(error.message); }
    if (current===epoch) { await loadJobs();if(current!==epoch) return;window.MisraLedgerWorkflows?.restoreJobs(jobs,initial ? params.get('job_id') : null);if(initial && ['setup','upload'].includes(params.get('view'))) window.MisraLedgerWorkflows?.show(params.get('view'));if(initial && ['export','activity'].includes(params.get('view'))) {setView(params.get('view'));if(currentView==='export') window.MisraLedgerExport?.show();}if(initial && params.get('view')==='insights'){setView('insights');window.MisraTeaching?.insights();} if(initial && window.MisraWorkspacePage==='setup' && params.get('tab')!=='sources')window.MisraAssessmentGuide?.show('start');syncURL();schedule(); }
  }
  function resetEvidence() {
    ++inputRequest; inputQuestion=''; savedInput=null; inputPolicy=null;
    window.MisraPaperHighlights?.clear();
    $('grading-controls').hidden=true;
    $('page-controls').hidden=true; $('viewer-tools').hidden=true; zoom=100; $('paper-status').textContent=''; $('paper-name').textContent=''; $('grade-editor').innerHTML=''; $('location-note').textContent='';
    $('paper-viewport').innerHTML='<div class="empty"><p>Select a paper to view the full original page.</p></div>';
  }
  async function choosePaper(id,{initial=false,unguarded=false,background=false}={}) {
    if (!unguarded && !await canLeave(paperRoute(id)==='extraction')) return;
    const selectedPaper=papers.find(paper=>paper.id===id);
    if(!initial&&!unguarded&&selectedPaper&&paperRoute(id)==='extraction'){dirty=identityDirty=false;location.href=nativeLink('submission',{id,question_id:'',source_id:''});return;}
    const previousQuestion=questionId, previousPage=pageIndex, retained=paperId===id && Boolean(results);
    const current=++paperEpoch, examCurrent=epoch; ++locationEpoch;
    paperId=id; dirty=identityDirty=false; clearError(); renderPapers();
    const signature=paperResultSignature();
    $('selected-paper-copy').hidden=false;$('selected-paper-copy').textContent='Selected paper: '+(papers.find(p=>p.id===id)?.extracted_student_name || 'Name missing');
    if(window.MisraWorkspacePage==='grading' || !initial && !unguarded) $('paper-picker').open=false;
    setView(currentView);
    if(!retained) { questionId=''; results=extraction=null; resetEvidence(); $('question-detail').innerHTML='<div class="empty" role="status">Reading the saved extraction and grades…</div>'; }
    syncURL();
    try {
      const [record,report]=await Promise.all([MisraAPI.results(id),MisraAPI.extractionReview(id)]);
      if (current!==paperEpoch || examCurrent!==epoch || (background && resultRefreshBlocked())) return;
      if (record?.submission?.id!==id || report?.submission?.id!==id || record.submission.exam_id!==examId || !Array.isArray(report.questions) || !Array.isArray(record.answers)) throw new Error('Paper response is incomplete or belongs to another assessment. Reload before reviewing.');
      const count=papers.find(p=>p.id===id)?.grading_summary?.graded_count;
      if(background && currentGradingJob()?.status==='completed' && count>record.answers.filter(answer=>score(answer)!=null).length) {
        throw new Error('The saved marks are still syncing. Refreshing the paper…');
      }
      const visibleQuestion=background ? questionId : previousQuestion;
      const visiblePage=background ? pageIndex : previousPage;
      results=record; extraction=report;selectedJobSignature=signature;renderIdentity();
      const wanted=initial ? params.get('question_id') : retained ? visibleQuestion : null;
      questionId=report.questions.find(r=>r.question.id===wanted)?.question.id || report.questions.find(r=>record.answers.find(a=>a.question_id===r.question.id)?.needs_review)?.question.id || report.questions[0]?.question.id || '';
      renderQuestion(); if(retained && questionId===visibleQuestion && visiblePage<Number(report.submission.page_count)) showPage(visiblePage); syncURL();
      return true;
    } catch (error) { if (current===paperEpoch && examCurrent===epoch) { showError(error.message); if(!retained) $('question-detail').innerHTML='<div class="empty"><button type="button" data-reload-paper>Reload saved paper</button></div>'; else { const button=document.createElement('button'); button.type='button';button.dataset.reloadPaper='';button.textContent='Reload saved paper';$('error').append(' ',button); } } return false; }
  }
  function renderQuestion(revealSelected=false) {
    const row=currentRow(), answer=currentAnswer(), pack=answer?.grading_raw_response?.grading_package;
    const pageCount=Number(extraction?.submission.page_count) || 0;
    $('paper-name').textContent=extraction?.submission.extracted_student_name || 'Name missing';
    const paper=papers.find(p=>p.id===paperId);
    const ocrJob=paper?.latest_ocr_job, gradeJob=currentGradingJob();
    const ocrState=active.has(ocrJob?.status) ? 'Processing…' : ocrJob?.status==='failed' || paper?.status==='error' ? 'Needs attention' : extraction?.readiness?.bulk_grading_allowed ? 'ready' : 'check evidence';
    const gradeState=gradeJob?.status==='stopping' ? 'Stopping…' : gradeJob?.status==='stopped' ? 'Stopped' : active.has(gradeJob?.status) ? 'Processing…' : gradeJob?.status==='failed' ? 'Grading couldn’t finish' : paper?.grading_summary?.complete ? 'complete' : paper?.grading_summary?.graded_count ? 'partly graded' : 'not started';
    $('paper-status').innerHTML=`<span><span data-i18n>Extraction:</span> <span data-i18n>${esc(ocrState)}</span></span><span><span data-i18n>Grading:</span> <span data-i18n>${esc(gradeState)}</span></span>`;
    $('original-link').href=nativeLink('submission',{id:paperId});
    $('grading-controls').hidden=currentView!=='papers' || !row;
    if (!row) { $('question-detail').innerHTML='<div class="empty"><h2>No paper-assessed questions</h2><p>Check assessment setup in Rubric Studio. External practical work is not graded here.</p></div>'; return; }
    const revisions=(row.sources||[]).map(source=>source.area_revision).filter(Boolean),usedRevisions=new Set((pack?.selected_answer_areas||[]).map(area=>area.id));
    const correctionPending=revisions.some(revision=>!usedRevisions.has(revision.id));
    const correctionNotice=revisions.length?`<div class="notice"><p>${correctionPending?'Corrected extraction is saved. Regrade this answer to update the AI proposal.':'This AI proposal uses the confirmed extraction correction.'}</p>${answer?.score!=null?`<button type="button" data-regrade-corrected ${busy||active.has(gradeJob?.status)?'disabled':''}>Regrade corrected answer</button>`:''}<a href="${nativeLink('submission',{id:paperId})}">Review extraction</a></div>`:'';
    const definitions=new Map((pack?.rubric?.criteria || []).map(c=>[c.id,c]));
    const human=new Map((currentLabel()?.human_criteria_scores || []).map(c=>[c.criterion_id,c]));
    const criteria=Array.isArray(answer?.criteria_scores) ? answer.criteria_scores : [];
    const pages=[...new Set((row.sources || []).map(s=>s.page_index))].filter(n=>Number.isInteger(n) && n>=0 && n<pageCount).sort((a,b)=>a-b);
    pageIndex=pages[0] ?? 0;
    const refs=pack?.course_references;
    const passages=Array.isArray(refs?.passages) ? refs.passages : [];
    const policyNames={method_credit:'Method credit',arithmetic_error_policy:'Arithmetic errors',units_policy:'Units',notation_policy:'Notation',custom_instructions:'Instructor instructions'};
    const policyBrief=Object.entries(policyNames).filter(([key])=>typeof pack?.policy?.[key]==='string' && pack.policy[key]).map(([key,label])=>`${label}: ${pack.policy[key]}`).join(' · ');
    const policyFields=Object.entries(pack?.policy || {}).filter(([,value])=>['string','number','boolean'].includes(typeof value) && value!=='');
    const key=pack?.answer_key;
    const reference=key?.mode==='no_fixed_answer' ? 'No fixed answer. Evaluate against the approved criteria.' : key?.reference_text || key?.text;
    const savedAlternatives=Array.isArray(key?.alternatives) ? key.alternatives : key?.acceptable_answers;
    const alternatives=Array.isArray(savedAlternatives) ? savedAlternatives.filter(value=>typeof value==='string' && value) : [];
    const verification=answer?.grading_raw_response?.verification;
    const reviewSummary=answer?.score!=null&&window.MisraReviewSummary?window.MisraReviewSummary.summarize(answer,pack?.rubric?.criteria):null;
    const flagged=reviewSummary?.priorityIds||new Set();
    const stage=(name,text,state)=>`<div data-state="${state}"><strong>${name}</strong><span>${text}</span></div>`;
    const verificationLimited=verification?.reason==='ollama_capacity';
    const agentStatus=`<div class="agent-strip ai-stages" aria-label="AI assessment stages">${stage('Extraction agent',row.answer?'Answer recorded':'Answer needs checking',row.answer?'done':'warn')}${stage('Assessment agent',answer?.score!=null?'Grade proposed':'Awaiting grading',answer?.score!=null?'done':'idle')}${stage('Verification agent',verification?.status==='checked'?'AI check complete':verification?.status==='needs_review'||verificationLimited?'Instructor check requested':'No AI verification recorded',verification?.status==='checked'?'done':verification?.status==='needs_review'||verificationLimited?'warn':'idle')}</div>`;
    // The AI rationale is often the criterion feedback concatenated; show it only when it adds something.
    const rationale=String(answer?.reasoning||answer?.feedback||'').trim();
    const echoed=criteria.filter(c=>c.feedback&&rationale.includes(String(c.feedback).slice(0,30))).length;
    const rationaleAdds=rationale&&!(criteria.length&&echoed>=Math.ceil(criteria.length/2));
    const evidenceText=revisions.length?(row.sources||[]).map(source=>source.area_revision?.text??source.extracted_text).join('\n'):answer?.raw_ocr_text||row.answer?.raw_ocr_text||'No extracted answer recorded.';
    const sourceLine=refs?.scope_version_id||refs?.scope_version_number?`${refs.scope_origin==='assessment'?'Assessment default':'Question sources'}${refs.scope_version_number?` · revision ${number(refs.scope_version_number)}`:''}`:'No course-source snapshot recorded for this run.';
    const evidence=answer?.score!=null?`<details class="evidence-more"><summary>Evidence, rules &amp; AI rationale</summary>
      <h3>Extracted answer</h3><pre dir="auto">${esc(evidenceText)}</pre>
      ${rationaleAdds?`<h3>AI rationale</h3><p dir="auto">${esc(rationale)}</p>`:''}
      ${pack?`${reference||alternatives.length?`<h3>Answer key</h3>${reference?`<pre dir="auto">${esc(reference)}</pre>`:''}${alternatives.length?`<ul>${alternatives.map(value=>`<li dir="auto">${esc(value)}</li>`).join('')}</ul>`:''}`:`<h3>Marking guide</h3><p dir="auto">${excerpt((pack?.rubric?.criteria||[]).map(c=>c.description).filter(Boolean).join(' '))||'No marking-guide excerpt recorded.'}</p>`}
      ${policyFields.length?`<h3>Scoring policy</h3><dl class="saved-policy">${policyFields.map(([name,value])=>`<div><dt>${esc(policyNames[name]||name.replaceAll('_',' '))}</dt><dd dir="auto">${esc(value)}</dd></div>`).join('')}</dl>`:''}
      <h3>Course sources</h3><p class="${refs?.scope_version_id||refs?.scope_version_number?'':'muted'}" data-i18n>${esc(sourceLine)}</p>
      ${passages.length?`<div class="saved-source-passages">${passages.map(r=>`<details><summary><span data-i18n>Read saved passage</span> · <bdi>${esc(r.title)}</bdi>${r.material_version_number!=null?` · <span data-i18n>Revision</span> ${number(r.material_version_number)}`:''} · <span data-i18n>Page</span> ${number(Number(r.page_index)+1)}</summary><pre dir="auto">${esc(r.text)}</pre></details>`).join('')}</div>`:''}`:'<p>This older run has no complete package snapshot. Open history in Exams for retained records.</p>'}
    </details>`:`<details class="evidence-more"><summary>Extracted answer</summary><pre dir="auto">${esc(evidenceText)}</pre></details>`;
    $('question-detail').innerHTML=`<div class="question-top"><h2>Question ${esc(row.question.question_number)}</h2><label class="visually-hidden" for="question-select">Question</label><select id="question-select">${extraction.questions.map(r=>`<option value="${esc(r.question.id)}" ${r.question.id===questionId ? 'selected' : ''}>Question ${esc(r.question.question_number)} · ${number(r.question.max_score)} marks</option>`).join('')}</select><a class="mobile-evidence-link" href="#evidence-title">See paper &amp; edit grade</a></div>
      <p class="question-copy" dir="auto">${esc(row.question.question_text)}</p>
      ${agentStatus}${correctionNotice}${verificationLimited?`<p class="notice" data-i18n>${esc(verification.summary)}</p>`:''}${answer?.score!=null ? window.MisraReview?.render(answer)||'' : ''}
      ${criteria.length ? `<table class="criteria-table"><thead><tr><th>Criterion</th><th>Mark</th><th>AI feedback</th></tr></thead><tbody>${criteria.map(c=>`<tr class="${flagged.has(c.criterion_id)?'criterion-flagged':''}"><td><strong>${esc(definitions.get(c.criterion_id)?.title || definitions.get(c.criterion_id)?.description || 'Recorded criterion')}</strong>${flagged.has(c.criterion_id)?' <span class="ai-flag" data-i18n>Check</span>':''}<small>${esc(definitions.get(c.criterion_id)?.description || '')}</small></td><td class="score">${number(human.get(c.criterion_id)?.points_earned ?? c.points_earned)} / ${number(c.max_points)}${human.has(c.criterion_id) ? '<small>Instructor mark</small>' : ''}</td><td class="criterion-feedback">${esc(c.feedback)}${c.uncertainties?.length ? `<p class="muted">${esc(c.uncertainties.join('; '))}</p>` : ''}</td></tr>`).join('')}</tbody></table>` : `<div class="question-more"><p>${answer ? 'This answer has not been graded yet.' : 'No extracted answer is mapped to this question.'}</p></div>`}
      ${row.mapping_flags?.length ? `<p class="notice">${esc(row.mapping_flags.map(f=>f.message).join(' '))} <a href="${nativeLink('submission',{id:paperId})}">Check this answer in Extraction</a></p>` : ''}
      ${extraction.grading_scope?.kind==='paper_only' ? '<p class="notice">Paper component only. External practical questions are excluded—not scored as zero.</p>' : ''}
      ${evidence}
      ${answer?.score!=null ? `<a href="${nativeLink('grade-results',{id:paperId})}">Full grading history and review tools</a>` : ''}`;
    window.MisraTeaching?.showEvidence(pack,criteria);
    $('question-select').addEventListener('change',async event=>{ const selected=event.target.value; if (!await canLeave()) { event.target.value=questionId; return; } dirty=false; questionId=selected; renderQuestion(true); syncURL(); });
    if (pageCount>0) {
      $('page-controls').hidden=false;
      $('viewer-tools').hidden=false;
      $('page-select').innerHTML=Array.from({length:pageCount},(_,n)=>`<option value="${n}">Page ${n+1} of ${pageCount}</option>`).join('');
      showPage(pageIndex,revealSelected);
    }
    renderEditor(answer,criteria,definitions,human);
    renderGradingRun();
    if(inputQuestion!==questionId) loadGradingInput();
  }
  function renderIdentity() {
    if(!extraction) {$('paper-identity').innerHTML='';return;}
    const submission=extraction.submission,missing=!submission.extracted_student_name || !submission.extracted_student_number;
    $('paper-identity').innerHTML=`<details class="identity-inline" ${missing ? 'open' : ''}><summary>${missing ? 'Student details need checking' : 'Student details · check against the paper'}</summary><p>These details identify the exported grade. Verify the name and student number against the original paper.</p><form id="native-identity-form"><div class="author-grid"><div class="field"><label for="native-student-name">Student name</label><input id="native-student-name" value="${esc(submission.extracted_student_name)}" maxlength="255"></div><div class="field"><label for="native-student-number">Student number / Blackboard username</label><input id="native-student-number" value="${esc(submission.extracted_student_number)}" maxlength="100"></div></div><button type="submit">Save student details</button><p id="identity-save-state" role="status">${missing ? 'Missing details can block export.' : 'Saved details shown. OCR identity is not automatically verified.'}</p></form></details>`;
    $('native-identity-form').addEventListener('input',()=>{identityDirty=true;$('identity-save-state').textContent='Unsaved student details';});
    $('native-identity-form').addEventListener('submit',async e=>{e.preventDefault();if(identityBusy || busy)return;identityBusy=true;const form=e.currentTarget;[...form.elements].forEach(el=>el.disabled=true);const id=paperId;try {const report=await MisraAPI.updateSubmissionMetadata(id,{student_name:$('native-student-name').value.trim() || null,student_number:$('native-student-number').value.trim() || null});if(report?.submission?.id!==id)throw new Error('Identity response was incomplete. Check saved details before retrying.');Object.assign(submission,report.submission);identityDirty=false;renderIdentity();$('identity-save-state').textContent='Student details saved.';$('paper-name').textContent=submission.extracted_student_name || 'Name missing';$('selected-paper-copy').textContent='Selected paper: '+(submission.extracted_student_name || 'Name missing');await refreshPapers();}catch(error){$('identity-save-state').textContent=error.message+' Your entries remain here; check saved state before retrying.';}finally{identityBusy=false;[...form.elements].forEach(el=>el.disabled=false);}});
  }
  function setView(view) {
    currentView=view;
    document.body.classList.toggle('paper-selected',Boolean(paperId));
    const tasks=['setup','upload','export','activity','insights'];
    $('ledger-setup').hidden=view!=='setup'; $('ledger-upload').hidden=view!=='upload';
    $('ledger-export').hidden=view!=='export';$('ledger-activity').hidden=view!=='activity';
    $('ledger-insights').hidden=view!=='insights';
    document.querySelector('.paper-section').hidden=tasks.includes(view); $('question-detail').hidden=tasks.includes(view) || !paperId;
    $('paper-identity').hidden=tasks.includes(view) || !paperId;
    $('grading-controls').hidden=tasks.includes(view) || !currentRow();
    document.querySelector('.evidence-panel').hidden=tasks.includes(view) || !paperId;
    document.querySelector('.ledger-layout').classList.toggle('workflow-open',tasks.includes(view) || !paperId);
    ['sources-link','papers-tab','export-link','insights-link'].forEach(id=>$(id).removeAttribute('aria-current'));
    $(view==='setup' ? 'sources-link' : view==='insights' ? 'insights-link' : view==='export' ? 'export-link' : 'papers-tab').setAttribute('aria-current','page');
    syncURL();
  }
  async function showPage(index,revealSelected=false) {
    const count=Number(extraction?.submission.page_count)||0;
    if (!Number.isInteger(index) || index<0 || index>=count || !paperId) return;
    if(await window.MisraPaperHighlights?.canLeave()===false){$('page-select').value=String(pageIndex);return;}
    window.MisraPaperHighlights?.clear();
    const current=++locationEpoch, selectedPaper=paperId;
    pageIndex=index; $('page-select').value=String(index); $('previous-page').disabled=index===0; $('next-page').disabled=index===count-1;
    $('paper-viewport').innerHTML=`<div class="paper-image"><img id="original-paper" alt="Full original submitted paper, page ${index+1}" src="${esc(MisraAPI.submissionPageUrl(selectedPaper,index))}"><div id="evidence-boxes"></div></div>`;
    const img=$('original-paper');
    setZoom(zoom);
    routeScope.listen(img,'error',()=>{if(current===locationEpoch) $('paper-viewport').innerHTML='<div class="empty"><p>Original page could not load.</p><button type="button" data-reload-page>Reload this page</button></div>';});
    $('location-note').textContent=window.MisraLocale?.text('Loading saved answer locations…')||'Loading saved answer locations…';
    $('evidence-boxes').setAttribute('aria-busy','true');
    const sources=(currentRow()?.sources || []).filter(s=>s.page_index===index).map(source=>({...source,question_number:currentRow().question.question_number}));
    let locations={},locationsFailed=false; try { locations=await MisraEvidence.pageLocations(selectedPaper,index); } catch (_) { locationsFailed=true; }
    if (current!==locationEpoch || selectedPaper!==paperId || !$('evidence-boxes')) return;
    MisraPaperHighlights.mount({paperId:selectedPaper,pageIndex:index,sources,locations,locationsFailed,revealSelected,editable:false,extractionUrl:nativeLink('submission',{id:paperId}),canEdit:()=>!busy&&!identityBusy,onRetryLocations:()=>showPage(index,true),onRetryImage:()=>showPage(index,true)});
  }
  function setZoom(value) {
    zoom=Math.min(300,Math.max(100,value));
    const image=$('paper-viewport').querySelector('.paper-image'); if(image) image.style.width=`${zoom}%`;
    $('paper-zoom').value=`${zoom}%`; $('zoom-out').disabled=zoom===100; $('zoom-in').disabled=zoom===300;
  }
  function currentGradingJob() {
    const paperJob=papers.find(p=>p.id===paperId)?.latest_grading_job;
    const listed=jobs.find(j=>j.submission_id===paperId && j.job_type==='grade_submission');
    if(jobsUnavailable && paperJob)return paperJob;
    if (listed && listed.id===paperJob?.id) {
      const paperTime=paperJob.updated_at || '', activityTime=listed.updated_at || '';
      if (paperTime!==activityTime) return paperTime>activityTime ? paperJob : listed;
      if (active.has(paperJob.status)!==active.has(listed.status)) return active.has(paperJob.status) ? listed : paperJob;
      return listed;
    }
    if(listed && active.has(listed.status))return listed;
    return paperJob || listed;
  }
  function gradingInputLocked() {
    return papers.some(p=>active.has(p.latest_grading_job?.status)) ||
      !jobsUnavailable && jobs.some(j=>j.exam_id===examId && j.job_type==='grade_submission' && active.has(j.status));
  }
  function updateGradingInput() {
    const locked=gradingInputLocked();
    $('grading-input-lock').hidden=!locked;
    $('grading-input').disabled=busy || savedInput===null || locked;
    $('save-grading-input').disabled=$('grading-input').disabled || !inputDirty();
    $('save-grading-input').hidden=locked;
    $('discard-grading-input').hidden=!inputDirty();
    $('discard-grading-input').disabled=busy;
    const start=$('grading-run').querySelector('[data-grade]');
    if(start) start.disabled=busy || savedInput===null || inputDirty() || !extraction?.readiness?.bulk_grading_allowed;
    const resume=$('grading-run').querySelector('[data-retry]');
    if(resume) resume.disabled=busy;
  }
  function inputStatus(message='') {
    const status=$('grading-input-status');
    status.textContent=message;
    status.hidden=!message;
  }
  function setSavedInput(policy) {
    inputPolicy=policy;
    savedInput=policy?.enabled===false ? 'adaptive' : policy?.mode==='image_text' ? 'image_text_required' : policy?.mode || 'adaptive';
    const select=$('grading-input');
    select.querySelector('[data-saved-mode]')?.remove();
    if(![...select.options].some(option=>option.value===savedInput)) {
      const option=new Option(gradingModes[savedInput],savedInput);
      option.dataset.savedMode='';option.dataset.i18n='';option.disabled=true;select.add(option);
    }
    select.value=savedInput;
  }
  async function loadGradingInput() {
    const id=inputQuestion=questionId, request=++inputRequest;
    savedInput=null; inputPolicy=null; $('grading-input').selectedIndex=-1;
    $('retry-grading-input').hidden=true;
    inputStatus('Loading grading input…');updateGradingInput();
    try {
      const policy=await MisraAPI.gradingPolicy(id).catch(error=>{if(error.status===404)return null;throw error;});
      if(request!==inputRequest || routeScope.signal.aborted)return;
      if(policy && !Object.hasOwn(gradingModes,policy.mode))throw Error('Could not load grading input.');
      setSavedInput(policy);
      inputStatus(policy?.enabled===false ? 'The saved policy is disabled. Adaptive is currently used.' : '');
    } catch(error) {
      if(request!==inputRequest || routeScope.signal.aborted)return;
      inputStatus('Could not load grading input.');$('retry-grading-input').hidden=false;
    } finally { if(request===inputRequest && !routeScope.signal.aborted)updateGradingInput(); }
  }
  async function saveGradingInput(event) {
    event.preventDefault();
    const select=$('grading-input');
    if(select.disabled || !inputDirty() || gradingInputLocked())return;
    const mode=select.value;
    if(!['adaptive','image_text_required','text_only'].includes(mode))return;
    const {audit_rate,min_validated_samples,material_absolute_points,material_relative_ratio,notes}=inputPolicy || {};
    busy=true;updateGradingInput();inputStatus('Saving grading input…');
    try {
      const policy=await MisraAPI.updateGradingPolicy(questionId,{mode,audit_rate,min_validated_samples,material_absolute_points,material_relative_ratio,notes});
      if(policy?.mode!==mode)throw Error('Could not confirm the saved grading input.');
      setSavedInput(policy);inputStatus('Grading input saved.');
    } catch(error) { inputStatus(error.message); }
    finally { busy=false;updateGradingInput(); }
  }
  function renderGradingRun() {
    const panel=$('grading-run');
    const job=currentGradingJob();
    let markup='';
    if(active.has(job?.status) || ['failed','stopped','paused','cancelled'].includes(job?.status)) {
      const running=active.has(job.status);
      const canContinue = !running && job.operation!=='regrade_corrected_answer' &&
        extraction?.readiness?.bulk_grading_allowed && Array.isArray(results?.answers) &&
        extraction.questions.some(row=>score(results.answers.find(answer=>answer.question_id===row.question.id))==null);
      const title=job.status==='stopping' ? 'Stopping grading…' : job.status==='stopped' ? 'Grading stopped'
        : job.status==='pausing' ? 'Pausing grading…' : job.status==='paused' ? 'Grading paused'
        : job.status==='cancelling' ? 'Cancelling grading…' : job.status==='cancelled' ? 'Grading cancelled'
        : job.status==='queued' ? 'AI grading queued' : running ? 'AI grading in progress' : 'Grading couldn’t finish';
      const progress=running ? MisraJobStatus.progress(job) : '';
      const continueLabel = job.status === 'cancelled' ? 'Start remaining grading with current AI setup' : 'Continue with current AI setup';
      const useCurrent=canContinue ? `<button type="button" class="primary" data-grade data-continue-from="${esc(job.id)}" data-i18n disabled>${continueLabel}</button>` : '';
      const resume=job.status==='stopped'
        ? `<button type="button" ${useCurrent?'':'class="primary"'} data-retry="${esc(job.id)}" data-i18n>${useCurrent?'Resume grading with original setup':'Resume grading'}</button>` : '';
      const action=useCurrent+resume;
      const activityLabel = job.status === 'paused' ? 'Resume in Activity' : job.status === 'failed' && !action ? 'Open Activity to retry' : 'View activity';
      markup=`<header><h2 id="grading-run-title" data-i18n>${title}</h2><a href="activity.html" data-i18n>${activityLabel}</a></header><p role="status" data-i18n>${esc(MisraJobStatus.message(job))}</p>${progress}${MisraJobStatus.details(job,esc)}${action?`<div class="inline-actions">${action}</div>`:''}`;
    } else if(job?.status==='completed') {
      const saved=results?.answers?.some(a=>score(a)!=null);
      const stale=selectedJobSignature!==paperResultSignature();
      const ungraded=results?.answers?.find(a=>score(a)==null);
      const manual=job.manual_marking_count && (ungraded || !results);
      const title=manual ? 'Manual marking needed' : job.incomplete_comparison_count ? 'Grading finished with incomplete comparisons' : 'AI grading finished';
      const message=stale ? 'Refreshing saved grades…' : manual || job.incomplete_comparison_count ? MisraJobStatus.message(job)
        : saved ? 'Saved grades are ready to review.' : 'No grade is available in the saved result. Check Activity before retrying.';
      const reload=(stale || (!saved && !manual)) ? '<button type="button" data-reload-paper>Reload saved paper</button>' : '';
      const mark=manual ? `<a class="native-button" href="grading.html?${esc(new URLSearchParams({exam_id:examId,submission_id:paperId,view:'manual',...(ungraded?.question_id ? {question_id:ungraded.question_id} : {})}))}" data-i18n>Mark by question</a>` : '';
      markup=`<header><h2 data-i18n>${title}</h2><a href="activity.html" data-i18n>View activity</a></header><p role="status" data-i18n>${esc(message)}</p>${MisraJobStatus.progress(job)}${reload}${mark}`;
    } else if(extraction && !results?.answers?.some(answer=>answer.score!=null)) {
      const ready=extraction.readiness?.bulk_grading_allowed;
      const message=ready ? 'The paper is ready for AI grading.' : (extraction.readiness?.blocking_reasons || []).join(' ') || 'Check extraction and approved assessment setup before grading.';
      markup=`<header><p data-i18n>${esc(message)}</p><button type="button" class="primary" data-grade disabled>Grade paper with AI</button></header>`;
    } else if(extraction && currentAnswer()?.score==null) {
      markup=`<p data-i18n>This paper already has recorded grades.</p><a href="${nativeLink('grade-results',{id:paperId})}">Full grading history and review tools</a>`;
    }
    if(panel.dataset.markup!==markup){panel.dataset.markup=markup;panel.innerHTML=markup;}
    updateGradingInput();
  }
  function renderEditor(answer,criteria,definitions,human) {
    if (!answer || answer.score==null) {
      $('grade-editor').innerHTML='';return;
    }
    const confidence=answer.final_confidence ?? answer.llm_confidence;
    const exact=answer.grading_raw_response?.grading_package?.rubric?.scoring_contract==='exact';
    const criterionControls=criteria.map(c=>{
      const definition=definitions.get(c.criterion_id),value=Number(human.get(c.criterion_id)?.points_earned??c.points_earned);
      const attributes=`data-criterion="${esc(c.criterion_id)}" data-max="${Number(c.max_points)}" required`;
      const marks=definition?.scoring_type==='binary'?[0,Number(c.max_points)]:definition?.performance_levels?.map(level=>Number(level.points_earned));
      const control=exact&&marks?.length?`<select ${attributes}>${[...marks].sort((a,b)=>b-a).map(mark=>`<option value="${mark}" ${mark===value?'selected':''}>${number(mark)}</option>`).join('')}</select>`:
        `<input type="number" ${attributes} min="0" max="${Number(c.max_points)}" step="0.01" value="${value}">`;
      return `<label>${esc(definition?.title||definition?.description||'Recorded criterion')} / ${number(c.max_points)}${control}</label>`;
    }).join('');
    $('grade-editor').innerHTML=`<form id="instructor-grade" class="grade-form"><h3>Instructor grade · Question ${esc(currentRow().question.question_number)}</h3>${answer.grading_raw_response?.grading_package?.selected_answer_areas?.length?'<p>New AI proposal: '+number(answer.score)+' / '+number(answer.max_score)+'. Review before saving your final grade.</p><button type="button" id="use-ai-proposal">Use AI proposal</button>':''}<div class="grade-row"><span class="recorded">${number(score(answer))} / ${number(answer.max_score)}</span><label class="visually-hidden" for="instructor-score">Instructor score</label><input type="number" id="instructor-score" min="0" max="${Number(answer.max_score)}" step="0.01" value="${Number(score(answer))}" required><button class="primary" type="submit">Save instructor grade</button></div>
      <p class="confidence">${confidence==null ? 'Model estimate not recorded' : `Model estimate ${number(confidence)}% · uncalibrated`}. Not a probability that this grade is correct. <strong>${answer.needs_review ? 'Instructor review required.' : 'Not flagged; still check the work.'}</strong></p>
      <label for="decision-reason">Decision reason <small>required for a changed grade</small></label><select id="decision-reason"><option value="">Choose a reason if changing the AI grade</option>${Object.entries(reasons).map(([id,label])=>`<option value="${id}">${label}</option>`).join('')}</select>
      <details class="criterion-edit"><summary>Adjust criterion marks (optional)</summary>${criterionControls}</details>
      <label for="instructor-note">Instructor note (optional)</label><textarea id="instructor-note" maxlength="1000">${esc(answer.teacher_notes || '')}</textarea>
      <label><input type="checkbox" id="review-warranted" ${answer.needs_review ? 'checked' : ''}> This answer needed instructor review</label>
      ${answer.needs_review?'<label><input type="checkbox" id="review-evidence-checked" required> I checked the original work and the flagged criteria before saving this decision</label>':''}
      ${['approved','overridden'].includes(answer.review_status)?'<button type="button" id="reopen-grade-review">Reopen saved decision for review</button>':''}
      <button type="button" id="discard-grade-changes" hidden>Discard changes</button><p role="status" id="save-status">${answer.teacher_override_score!=null ? (answer.grading_raw_response?.grading_package?.selected_answer_areas?.length?'Instructor grade retained':'Instructor override recorded') : 'AI grade recorded'} · AI suggested ${number(answer.score)} / ${number(answer.max_score)}</p><p role="alert" id="grade-error" class="form-error" hidden></p></form>`;
    const form=$('instructor-grade');
    const correctionRunning=active.has(papers.find(item=>item.id===paperId)?.latest_grading_job?.status)&&papers.find(item=>item.id===paperId)?.latest_grading_job?.operation==='regrade_corrected_answer';
    if(correctionRunning){form.inert=true;form.setAttribute('aria-busy','true');form.insertAdjacentHTML('beforebegin','<p class="notice" role="status" data-i18n>A new AI proposal is processing. Your saved instructor grade is retained.</p>');}
    form.addEventListener('input',event=>{
      dirty=true; $('save-status').textContent='Unsaved instructor-grade changes';
      $('discard-grade-changes').hidden=false;
      if (event.target.matches('[data-criterion]')) { form.dataset.criteriaDirty='true'; $('instructor-score').value=[...form.querySelectorAll('[data-criterion]')].reduce((sum,input)=>sum+Number(input.value),0).toFixed(2); }
    });
    form.querySelector('#use-ai-proposal')?.addEventListener('click',()=>{$('instructor-score').value=String(answer.score);$('instructor-score').dispatchEvent(new Event('input',{bubbles:true}));});
    form.addEventListener('submit',saveGrade);
    $('reopen-grade-review')?.addEventListener('click',async()=>{
      if(busy||dirty)return showError('Save or discard edits before reopening the saved decision.');
      const reason=await MisraWorkspace.confirm('The previous decision and score will remain in history.',{title:'Reopen this decision?',field:'Reason for another review',action:'Reopen decision'});
      if(!reason?.trim())return;
      busy=true;
      try{await MisraAPI.reopenReview(answer.id,{expected_reviewed_at:answer.reviewed_at,expected_label_id:currentLabel()?.id??null,expected_run_id:answer.grading_raw_response?.grading_run_id??null,reason:reason.trim()});await choosePaper(paperId,{unguarded:true});await refreshPapers();}
      catch(error){showError(error.message);}finally{busy=false;}
    });
    $('discard-grade-changes').addEventListener('click',()=>{if(busy)return;form.reset();delete form.dataset.criteriaDirty;dirty=false;$('grade-error').hidden=true;$('discard-grade-changes').hidden=true;$('save-status').textContent='Changes discarded. Saved grade restored.';$('instructor-score').focus({preventScroll:true});});
  }
  async function regradeCorrected(button){
    if(dirty||identityDirty||inputDirty()){showError('Save or discard your edits before regrading.');return;}
    if(!await canLeave()||busy)return;
    const answer=currentAnswer(),revisions=(currentRow()?.sources||[]).map(source=>source.area_revision?.id).filter(Boolean);
    if(!answer||!revisions.length)return;
    if(!await MisraWorkspace.confirm('The new proposal uses the confirmed extraction. Previous runs and instructor grades remain available.',{title:'Regrade this answer?',action:'Regrade answer'}))return;
    const key=JSON.stringify([answer.id,answer.grading_raw_response?.grading_run_id,revisions]);
    if(!regradeRequests.has(key))regradeRequests.set(key,crypto.randomUUID());
    busy=true;button.disabled=true;
    try{const response=await MisraAPI.regradeCorrectedAnswer(answer.id,{expected_run_id:answer.grading_raw_response?.grading_run_id??null,revision_ids:revisions,request_id:regradeRequests.get(key)});
      if(!response?.job?.id||response.answer_id!==answer.id)throw Error('Could not confirm regrading acceptance. Check Activity before trying again.');
      const paper=papers.find(item=>item.id===paperId);if(paper)paper.latest_grading_job=response.job;
      showToast('New grading proposal queued. Your instructor grade is retained.');await loadJobs();
    }catch(error){showError(error.message);}finally{busy=false;renderQuestion();schedule();}
  }
  routeScope.listen(document,'click',event=>{const button=event.target.closest('[data-regrade-corrected]');if(button)regradeCorrected(button);});
  async function saveGrade(event) {
    event.preventDefault(); if(busy) return;
    if(hasHighlightDraft()){showError('Save or cancel the highlight adjustment first.');return;}
    if(identityBusy || identityDirty) {showError('Save the student details before saving this grade.');return;}
    const form=event.currentTarget, answer=currentAnswer(), targetPaper=paperId;
    const value=Number($('instructor-score').value), reason=$('decision-reason').value;
    const criterionChanged=form.dataset.criteriaDirty==='true';
    const override=criterionChanged || Math.abs(value-Number(answer.score))>.001;
    const show=message=>{ $('grade-error').hidden=false; $('grade-error').textContent=message; };
    if(answer.needs_review&&!$('review-evidence-checked')?.checked){show('Check the original work and flagged criteria, then acknowledge that review before saving.');return;}
    if (!Number.isFinite(value) || value<0 || value>Number(answer.max_score)) { show('Enter a mark within this question’s score limits.'); return; }
    if (override && !reason) { show('Choose a decision reason before changing the AI grade.'); return; }
    const humanCriteria=criterionChanged ? [...form.querySelectorAll('[data-criterion]')].map(input=>({criterion_id:input.dataset.criterion,points_earned:Number(input.value),max_points:Number(input.dataset.max)})) : null;
    if(humanCriteria?.some(c=>!Number.isFinite(c.points_earned) || c.points_earned<0 || c.points_earned>c.max_points) || humanCriteria && Math.abs(humanCriteria.reduce((sum,c)=>sum+c.points_earned,0)-value)>.01) { show('Criterion marks must be valid and add up to the question total.'); return; }
    const body={action:override ? 'override' : 'approve',grading_run_id:answer.grading_raw_response?.grading_run_id || null,apply_as_current:true,human_score:override ? value : null,human_criteria_scores:humanCriteria,was_review_warranted:$('review-warranted').checked,review_reason_codes:override ? [reason] : [],review_reason_note:null,reviewer_notes:$('instructor-note').value.trim() || null};
    busy=true; $('grade-error').hidden=true; $('save-status').textContent='Saving instructor decision…'; [...form.elements].forEach(el=>el.disabled=true);
    let confirmed=false;
    try {
      const saved=await MisraAPI.resolveReview(answer.id,{...body,expected_review_token:answer.review_token});
      confirmed=true;
      if(saved?.answer) Object.assign(answer,saved.answer);
      dirty=false; $('save-status').textContent='Instructor decision saved. Refreshing recorded marks…'; busy=false;
      await choosePaper(targetPaper,{unguarded:true});
      await refreshPapers();
    } catch(error) { if(confirmed) showError(`Instructor decision saved, but the refreshed view could not load. ${error.message}`); else show(`${error.message} Your entries remain here. If the connection broke, check saved history before retrying.`); }
    finally { busy=false; [...form.elements].forEach(el=>el.disabled=false); }
  }
  async function refreshPapers() {
    const current=epoch,id=examId,request=++paperRequest;
    if(!id)return;
    try {
      const value=await MisraAPI.submissions(id);
      if(current!==epoch || request!==paperRequest) return;
      if(!Array.isArray(value)) throw Error('Paper list is incomplete.');
      papers=value.filter(p=>p.exam_id===id);
      paperListState='available';
      const exam=exams.find(exam=>exam.id===id);
      if(exam && exam.submission_count!==papers.length) {exam.submission_count=papers.length;renderAssessments();}
      renderPapers();
    } catch(error) {
      if(current!==epoch || request!==paperRequest) return;
      paperListState='unavailable';renderPapers();throw error;
    }
  }
  function paperResultSignature() {
    const paper=papers.find(p=>p.id===paperId), ocr=paper?.latest_ocr_job, grade=currentGradingJob();
    return JSON.stringify([paperId, ocr?.id, ocr?.status, grade?.id, grade?.status,
      grade?.progress_current, paper?.grading_summary?.graded_count, paper?.grading_summary?.recorded_score]);
  }
  function resultRefreshBlocked() {
    return dirty || busy || identityDirty || identityBusy || inputDirty() || hasHighlightDraft();
  }
  function schedule(delay = null) {
    routeScope.cancelTimer(timer); if(!examId) return;
    const current=epoch;
    timer=routeScope.later(async()=>{
      if(current!==epoch) return;
      await Promise.all([refreshPapers().catch(()=>{}),loadJobs()]);
      if(current!==epoch) return;
      try {
        if(!resultRefreshBlocked() && paperId && paperResultSignature()!==selectedJobSignature) {
          await choosePaper(paperId,{unguarded:true,background:true});
        }
      } finally {
        if(current===epoch) schedule();
      }
    },delay ?? (document.hidden ? 15000 : jobs.some(j=>active.has(j.status)) || active.has(currentGradingJob()?.status) ||
      (paperId && paperResultSignature()!==selectedJobSignature) ? 3000 : 20000));
  }
  routeScope.listen(document,'visibilitychange',()=>{
    if(!document.hidden && examId) schedule(0);
  });
  async function jobAction(button,retry=false) {
    if(busy || dirty || identityBusy || identityDirty || inputDirty() || window.MisraLedgerWorkflows?.hasUnsaved() || window.MisraLedgerExport?.isBusy()) { showError('Save or finish the current operation before starting another.'); return; }
    busy=true; button.disabled=true; clearError();
    try {
      if(retry) {
        const id=button.dataset.retry;
        const resumed=await MisraAPI.retryJob(id);
        if(resumed?.id!==id)throw Error('Grading acceptance is uncertain.');
        const paper=papers.find(p=>p.id===paperId && p.latest_grading_job?.id===id);
        if(paper)paper.latest_grading_job=resumed;
        jobs=jobs.map(job=>job.id===id?{...job,...resumed}:job);
        renderGradingRun();
      } else {
        const source=button.dataset.continueFrom;
        const response=source ? await MisraAPI.continueGrading(paperId,source) : await MisraAPI.gradeSubmission(paperId);
        if(!response?.job?.id)throw Error('Grading acceptance is uncertain.');
        const paper=papers.find(p=>p.id===paperId);
        if(paper)paper.latest_grading_job=response.job;
        renderGradingRun();
      }
      await refreshPapers();await loadJobs();
      if(!retry && !active.has(currentGradingJob()?.status))await choosePaper(paperId,{unguarded:true});
    }
    catch(error) { showError(`${error.message} Check background activity before retrying.`); }
    finally { busy=false;button.disabled=false;renderGradingRun();schedule(); }
  }
  $('assessment-list').addEventListener('click',e=>{const b=e.target.closest('[data-exam]'); if(b) chooseExam(b.dataset.exam);});
  $('paper-list').addEventListener('click',async e=>{
    const remove=e.target.closest('[data-remove-paper]');
    if(remove){if(busy||!await canLeave())return;if(!await MisraWorkspace.confirm('Remove this student paper and its saved extraction, grades and history? This cannot be undone.',{title:'Remove student paper?',action:'Remove paper'}))return;
      remove.disabled=true;try{await MisraAPI.deleteSubmission(remove.dataset.removePaper);await chooseExam(examId);}catch(error){showError(error.message);remove.disabled=false;}return;}
    if(e.target.closest('[data-refresh-papers]')) {await Promise.all([refreshPapers().catch(()=>{}),loadJobs()]);return;}
    const b=e.target.closest('[data-paper]'); if(b) choosePaper(b.dataset.paper);
  });
  routeScope.listen(document,'click',e=>{
    if(e.target.closest('[data-reload-paper]')) choosePaper(paperId);
    if(e.target.closest('[data-reload-page]')) showPage(pageIndex);
    if(e.target.closest('[data-reconnect]')) loadJobs();
    const retry=e.target.closest('[data-retry]'), grade=e.target.closest('[data-grade]'); if(retry || grade) jobAction(retry || grade,Boolean(retry));
  });
  $('assessment-search').addEventListener('input',renderAssessments); $('paper-search').addEventListener('input',renderPapers);
  $('grading-input').addEventListener('change',()=>{inputStatus(inputDirty()?'Save this change before starting grading.':'');updateGradingInput();});
  $('grading-input-form').addEventListener('submit',saveGradingInput);
  $('discard-grading-input').addEventListener('click',()=>{setSavedInput(inputPolicy);inputStatus();updateGradingInput();$('grading-input').focus();});
  $('retry-grading-input').addEventListener('click',loadGradingInput);
  function showReview() {setView('papers');$('paper-picker').open=true;reviewOnly=true; $('review-tab').setAttribute('aria-pressed','true'); $('papers-tab').removeAttribute('aria-current'); renderPapers();}
  $('review-tab').addEventListener('click',showReview);$('review-nav').addEventListener('click',showReview);
  $('papers-tab').addEventListener('click',()=>{setView('papers');$('paper-picker').open=true;reviewOnly=false; $('review-tab').setAttribute('aria-pressed','false'); renderPapers();});
  $('upload-link').addEventListener('click',()=>window.MisraLedgerWorkflows?.show('upload'));
  $('sources-link').addEventListener('click',()=>window.MisraLedgerWorkflows?.show('setup'));
  $('activity-link').addEventListener('click',()=>{setView('activity');loadJobs();});
  $('export-link').addEventListener('click',()=>{if(dirty || identityDirty || identityBusy || window.MisraLedgerWorkflows?.hasUnsaved()) {showError('Save your grade, identity or marking-guide edits before exporting. Files use recorded marks, not unsaved edits.');return;}setView('export');window.MisraLedgerExport?.show();});
  $('toggle-assessments').addEventListener('click',()=>{const hidden=$('assessment-index').hidden=!$('assessment-index').hidden;$('toggle-assessments').setAttribute('aria-expanded',String(!hidden));document.querySelector('.ledger-layout').classList.toggle('index-hidden',hidden);});
  $('next-action').addEventListener('click',async()=>{if(nextAction.kind==='paper') {setView('papers');await choosePaper(nextAction.id);}else if(nextAction.kind==='export') {$('export-link').click();}else if(nextAction.kind==='activity') {$('activity-link').click();}else window.MisraLedgerWorkflows?.show(nextAction.kind);});
  routeScope.listen(window,'misra:assessment-readiness',event=>{if(event.detail.examId===examId) {setupReady=event.detail.ready;updateNextAction();}});
  routeScope.listen(document,'click',async event=>{
    const button=event.target.closest('[data-open-saved-paper]');if(!button)return;
    const id=button.dataset.openSavedPaper;
    if(button.hasAttribute('data-open-extracted-paper')) {
      if(await canLeave(true))location.href=`extraction.html?${new URLSearchParams({exam_id:examId,submission_id:id})}`;
      return;
    }
    await refreshPapers().catch(()=>{});
    if(!papers.some(p=>p.id===id)) {showError('The saved paper is not yet listed. Refresh activity; do not upload again.');return;}
    setView('papers');await choosePaper(id);
  });
  routeScope.listen(window,'misra:ledger-task',event=>setView(event.detail.view));
  routeScope.listen(window,'misra:ledger-url-changed',syncURL);
  routeScope.listen(window,'misra:ledger-jobs-changed',()=>{renderPapers();refreshPapers().catch(()=>{});loadJobs();});
  $('previous-page').addEventListener('click',()=>showPage(pageIndex-1,true)); $('next-page').addEventListener('click',()=>showPage(pageIndex+1,true)); $('page-select').addEventListener('change',event=>showPage(Number(event.target.value),true));
  $('zoom-in').addEventListener('click',()=>setZoom(zoom+25)); $('zoom-out').addEventListener('click',()=>setZoom(zoom-25)); $('fit-paper').addEventListener('click',()=>setZoom(100));
  $('expand-paper').addEventListener('click',()=>{ $('expanded-viewer-host').append($('paper-viewer')); $('expand-paper').hidden=true; $('expanded-paper').showModal(); });
  $('close-paper').addEventListener('click',()=>$('expanded-paper').close());
  routeScope.listen($('expanded-paper'),'close',()=>{viewerHome.after($('paper-viewer')); $('expand-paper').hidden=false; $('expand-paper').focus({preventScroll:true});});
  routeScope.listen(window,'beforeunload',event=>{if(dirty || busy || identityDirty || identityBusy || inputDirty() || hasHighlightDraft() || window.MisraLedgerExport?.isBusy()) {event.preventDefault();event.returnValue='';}});
  window.MisraLedger={canLeave,nextAction:()=>nextAction,paperRoute};
  (async()=>{try{const user=await window.MisraCurrentUser;if(user.must_change_password){location.replace('account.html?required=1');return;}const values=await MisraAPI.exams();if(!Array.isArray(values)) throw new Error('Assessment list is incomplete.');exams=values;renderAssessments();const selected=exams.find(e=>e.id===params.get('exam_id')) || exams[0];if(selected) await chooseExam(selected.id,{initial:true});else {$('exam-context').textContent='Create your first assessment to start.';$('paper-list').innerHTML='<a class="button primary" href="assessments.html">Create assessment</a>';}}catch(error){showError(error.status===401 ? 'Sign in to open your private instructor workspace.' : error.message);}})();
})();
