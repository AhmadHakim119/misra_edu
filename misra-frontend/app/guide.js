/* One review and atomic approval for the assessment's exact saved foundations. */
(function(){
  'use strict';
  const routeScope=MisraWorkspace.page;
  const $=id=>document.getElementById(id),esc=value=>MisraUI.escapeHTML(String(value ?? ''));
  let exam=null,epoch=0,request=0,viewRequest=0,busy=false,loading=false,uncertain=false,data=null,stage='sources';
  let draftingState='';
  let draftingFailures=[];
  let preparation=null;
  const preparationWaitMs=60_000;
  const draftResponseDeadlineMs=7*60_000;
  const safe=()=>!busy && !window.MisraTeaching?.hasUnsaved() && !window.MisraLedgerEditors?.hasUnsaved() && !window.MisraAssessmentSources?.hasUnsaved();
  function controls(){
    $('guide-approve').disabled=busy || loading || uncertain || !data?.can_approve || !data.pending_count || !$('guide-confirm').checked || !safe();
    $('guide-confirm').disabled=busy || loading || !data;
    $('guide-refresh').disabled=busy || loading;
    document.querySelectorAll('.guide-steps button,[data-guide-step],[data-guide-generate],[data-guide-question],[data-guide-fix],[data-setup-path]').forEach(el=>{
      el.disabled=busy || (el.hasAttribute('data-guide-generate') && Boolean(preparation || loading));
    });
    document.querySelectorAll('[data-guide-stop-wait]').forEach(el=>el.hidden=!preparation || preparation.detached);
    document.querySelectorAll('[data-guide-draft-elapsed]').forEach(el=>el.hidden=!preparation || preparation.detached);
    document.querySelectorAll('[data-guide-open-wait]').forEach(el=>el.hidden=!preparation?.detached);
    $('guide-review').setAttribute('aria-busy',String(loading || (busy && !preparation)));
    const reopen=$('guide-reopen');if(reopen)reopen.disabled=busy||loading||uncertain||!data||!safe();
  }
  const sourceCopy=row=>row.sources && row.sources.mode!=='disabled' ? `${row.source_exception && row.source_exception.mode!=='inherit' ? 'Question exception' : 'Assessment sources'} · ${row.sources.bindings.length} reference(s)` : 'No course source selected';
  function sourcePages(indices){const ranges=[];for(const index of [...indices].sort((a,b)=>a-b)){const page=index+1,last=ranges.at(-1);if(last && page===last[1]+1)last[1]=page;else ranges.push([page,page]);}return ranges.map(([first,last])=>first===last?String(first):`${first}–${last}`).join(', ');}
  function focusEditor(editing) {
    $('guide-outline').hidden=editing;
    $('native-authoring').hidden=!editing;
    $('guide-questions-stage').dataset.editing=String(editing);
    $('ledger-setup').dataset.editing=String(editing);
  }
  function criterionReview(c, exact) {
    const binary=c.scoring_type==='binary'||c.partial_credit_allowed===false;
    const levels=[...(c.performance_levels||[])].sort((a,b)=>b.points_earned-a.points_earned);
    const evidence=c.required_evidence||[], errors=c.common_errors||[], alternatives=c.alternative_methods||[];
    const details=evidence.length||errors.length||alternatives.length?`<details class="guide-credit-review"><summary>Evidence and common mistakes</summary>
      ${evidence.length?`<ul>${evidence.map(item=>`<li dir="auto">${esc(item)}</li>`).join('')}</ul>`:''}
      ${errors.length?`<dl>${errors.map(item=>`<div><dt>${esc(item.description)}</dt><dd>${esc(item.guidance)}</dd></div>`).join('')}</dl>`:''}
      ${alternatives.length?`<p data-i18n>Valid alternatives</p><ul>${alternatives.map(item=>`<li dir="auto">${esc(item)}</li>`).join('')}</ul>`:''}</details>`:'';
    const marks=binary?`<span data-i18n>Full or zero</span><p>${esc(c.points)} / 0</p>`:
      `<span data-i18n>${exact?'Defined credit levels':'Legacy scaled credit'}</span>${levels.length?`<ul>${levels.map(level=>`<li><strong>${esc(level.points_earned)}</strong> <span dir="auto">${esc(level.description)}</span></li>`).join('')}</ul>`:''}`;
    return `<tr><th scope="row" dir="auto">${esc(c.title||c.description)}</th><td>${esc(c.points)}</td><td><p dir="auto">${esc(c.description)}</p>${details}</td><td>${marks}</td></tr>`;
  }
  function reviewCriteria(rubric) {
    return `<table class="guide-review-criteria" aria-label="Credit awarded"><thead><tr><th scope="col">Criterion</th><th scope="col">Max marks</th><th scope="col">What earns credit</th><th scope="col">Credit levels</th></tr></thead><tbody>${(rubric.criteria||[]).map(c=>criterionReview(c,rubric.scoring_contract==='exact')).join('')}</tbody></table>`;
  }
  function retainedReview(row){
    const rubric=row.rubric,key=row.answer_key;
    const reference=rubric.reference_context && rubric.reference_context!==key.reference_text ? rubric.reference_context : '';
    const alternatives=(rubric.acceptable_answers || []).filter(a=>!(key.acceptable_answers || []).includes(a));
    if(!reference && !alternatives.length && !rubric.notes)return '';
    return `<details class="guide-credit-review"><summary>Retained rubric references &amp; notes</summary><p>Standalone answer keys take precedence over older rubric references. These retained fields are included in this saved version.</p>${reference ? `<h5>Rubric reference context</h5><p class="guide-reference" dir="auto">${esc(reference)}</p>` : ''}${alternatives.length ? `<h5>Retained acceptable answers</h5><ul>${alternatives.map(a=>`<li>${esc(a)}</li>`).join('')}</ul>` : ''}${rubric.notes ? `<h5>Instructor notes</h5><p class="guide-reference" dir="auto">${esc(rubric.notes)}</p>` : ''}</details>`;
  }
  function previewCriteria(criteria) {
    if(!criteria?.length)return '';
    return `<details class="guide-criterion-preview"><summary><span data-i18n>Criteria</span> · ${criteria.length}</summary>
      <ul>${criteria.map(c=>`<li><span dir="auto">${esc(c.title||c.description)}</span><span>${esc(c.points)} marks</span></li>`).join('')}</ul></details>`;
  }
  function needsDraft(row){
    return row.needs_rubric_draft===true || row.rubric?.scoring_contract==='needs_exact_scoring';
  }
  function draftPanel(rows){
    const missing=rows.filter(needsDraft);
    if(!missing.length&&!draftingState)return '';
    const pendingIds = new Set(missing.map(row=>row.question_id));
    const failures = draftingFailures.filter(row=>pendingIds.has(row.id));
    return `<section class="guide-draft-panel" aria-label="Draft rubrics with AI">
      <div>${missing.length?`<h4>${missing.length===1?'One uploaded guide needs scoring rules':missing.length+' questions need explicit scoring rules'}</h4>
        <p>Your saved answer keys and marking guidance are kept. Convert them into criteria with explicit marks, then review the result.</p>`:''}
        <p data-guide-draft-status role="status">${esc(draftingState)}</p>
        <p data-guide-draft-elapsed aria-hidden="true" hidden></p>
        <div data-guide-draft-failures>${failures.length?`<ul>${failures.map(row=>`<li><strong>Question ${esc(row.number)}</strong>
          <p>${esc(row.message)}</p><button type="button" ${row.unconfirmed?'data-guide-question':'data-guide-fix'}="${esc(row.id)}">${row.unconfirmed?'Open question ':'Review AI suggestions &amp; fix question '}${esc(row.number)}</button></li>`).join('')}</ul>`:''}</div></div>
      <div class="inline-actions">${missing.length&&stage==='review'?'<button type="button" class="primary" data-guide-generate>Prepare unfinished scoring rules</button>':''}
      <button type="button" data-guide-stop-wait hidden>Stop waiting</button>
      <button type="button" data-guide-open-wait hidden>Open current question</button></div></section>`;
  }
  function renderAutomation(){
    const host=$('guide-automation');
    if(!data){host.hidden=true;return;}
    const missing=data.questions.filter(needsDraft),empty=!data.questions.length;
    host.hidden=stage==='start'||stage==='review';
    host.innerHTML=empty?`<div><span class="teacher-eyebrow">START HERE</span><h3>Let MISRA prepare your exam</h3><p>Upload your existing exam to extract questions and prepare drafts.</p></div><div class="automation-actions"><button type="button" class="primary automation-primary" data-setup-path="import">Upload my exam</button><button type="button" data-setup-path="scratch">Create questions instead</button></div>`:
      missing.length?`<div><span class="teacher-eyebrow">RECOMMENDED NEXT STEP</span><h3>Prepare scoring rules from your saved guide</h3><p>${missing.length} question${missing.length===1?' needs':'s need'} explicit scoring criteria. Your saved marking guidance and reference answers are used to prepare editable drafts, then review them together.</p></div><div class="automation-actions"><button type="button" class="primary automation-primary" data-guide-generate>Prepare ${missing.length===1?'scoring rules':'scoring rules for '+missing.length+' questions'}</button><button type="button" data-guide-step="review">Check what needs attention</button></div>`:
      !data.errors.length&&!data.pending_count?`<div><span class="teacher-eyebrow">READY FOR THE NEXT STEP</span><h3>Your saved marking guide is in place</h3><p>Continue to student papers. Setup checks still run before uploads.</p></div><div class="automation-actions"><a class="button primary automation-primary" href="upload.html?exam_id=${encodeURIComponent(exam.id)}">Continue to student papers</a><button type="button" data-guide-step="review">Review saved guide</button></div>`:
      `<div><span class="teacher-eyebrow">RECOMMENDED NEXT STEP</span><h3>${data.errors.length?'Review the items needing attention':data.pending_count?'Your saved guide is ready to review':'Review your saved marking guide'}</h3><p>${data.errors.length?'Open the review to see the blockers and go directly to the affected question.':'Check the questions and marking rules together before continuing.'}</p></div><div class="automation-actions"><button type="button" class="primary automation-primary" data-guide-step="review">${data.errors.length?'Review & resolve issues':'Review & approve guide'}</button></div>`;
  }
  function render(){
    renderAutomation();
    $('guide-total').textContent=data ? `${data.questions.length} questions · ${data.total_marks} marks · ${data.pending_count} saved draft definition(s)` : 'Loading saved definitions…';
    const rows=data?.questions || [];
    const summary=$('guide-start-summary');
    if(summary) summary.innerHTML=!data ? '<p>Loading your saved progress…</p>' : rows.length ? `<p><strong>${rows.length} saved questions · ${esc(data.total_marks)} marks</strong></p>${data.errors.length ? '<p class="form-error">Some saved items need attention before approval.</p>' : '<p>Your saved work is ready to continue.</p>'}<button type="button" class="primary" data-guide-step="${data.errors.length ? 'questions' : 'review'}">${data.errors.length ? 'Check saved questions' : 'Review saved guide'}</button>` : '<p>No questions added yet. Choose either option above to begin.</p>';
    if(data && summary && rows.length){
      const issues=rows.filter(row=>row.errors?.length);
      if(issues.length)summary.insertAdjacentHTML('beforeend',`<section aria-label="Questions needing attention"><h4>Check these questions</h4>${issues.map(row=>`<div class="setup-attention"><strong>Question ${esc(row.question_number)}</strong><ul>${row.errors.map(message=>`<li>${esc(message)}</li>`).join('')}</ul><button type="button" data-guide-question="${esc(row.question_id)}">Review question ${esc(row.question_number)}</button></div>`).join('')}</section>`);
      if(data.warnings.length)summary.insertAdjacentHTML('beforeend',`<details><summary>Additional review notes (${data.warnings.length})</summary><ul>${data.warnings.map(message=>`<li>${esc(message)}</li>`).join('')}</ul></details>`);
    }
    $('guide-outline').innerHTML=rows.length ? draftPanel(rows)+rows.map(row=>`<article class="guide-question-row"><div class="guide-question-number" dir="auto">${esc(row.question_number)}</div><div class="guide-question-content"><div><h4 class="guide-question-summary" dir="auto">${esc(row.question_text)}</h4>${row.question_text.length>180?`<details class="guide-full-question"><summary>Read full question</summary><p dir="auto">${esc(row.question_text)}</p></details>`:''}<p class="guide-question-state">${needsDraft(row)?'Question saved · scoring rules need preparation':esc(row.rubric_status)} · ${esc(sourceCopy(row))}</p><p>${esc(row.answer_key.mode==='no_fixed_answer' ? 'No fixed answer — marked against criteria' : 'Reference solution recorded')}</p>${row.errors.length ? `<p class="form-error">${row.errors.map(esc).join(' ')}</p>` : ''}</div>${needsDraft(row)?`<details class="saved-import-guidance"><summary>View the saved marking guidance</summary><p dir="auto" style="white-space:pre-wrap">${esc((row.rubric.criteria||[]).map(c=>c.description).filter(Boolean).join('\n\n'))}</p><p>This text is kept. Preparation turns it into explicit credit rules for review.</p></details>`:previewCriteria(row.rubric.criteria)}</div><div class="guide-question-action"><strong>${esc(row.max_score)} marks</strong><button type="button" data-guide-question="${esc(row.question_id)}" aria-label="Edit criteria for question ${esc(row.question_number)}">${needsDraft(row)?'Open builder':'Edit criteria'}</button></div></article>`).join('') : '<p>Add an exam question to start its marking guide. Questions stay drafts until you review and approve the assessment.</p>';
    if(!data){controls();return;}
    $('guide-review-content').innerHTML=`${draftPanel(rows)}${data.errors.length ? `<div role="alert" class="form-error"><h4>Resolve before approval</h4><ul>${data.errors.map(e=>`<li>${esc(e)}</li>`).join('')}</ul></div>` : ''}${data.warnings.length ? `<p class="notice">${data.warnings.map(esc).join(' ')}</p>` : ''}<p><strong>${data.questions.length} questions · ${data.total_marks} marks.</strong> ${data.pending_count ? `${data.pending_count} saved draft definition(s) will become active together.` : 'All saved definitions are already approved or retained legacy definitions.'}</p>${rows.map(row=>`<details class="guide-review-question"><summary>Question ${esc(row.question_number)} · ${esc(row.max_score)} marks · ${esc(row.rubric_status)}</summary><p>${esc(row.question_text)}</p>${needsDraft(row)?'<p>Generate a scoring draft for this question before approval.</p>':'<h4>Credit awarded</h4>'+reviewCriteria(row.rubric)}<h4>Reference answer (model solution)</h4><p class="guide-reference" dir="auto">${esc(row.answer_key.mode==='no_fixed_answer' ? 'No fixed answer. Evaluate against the approved rubric.' : row.answer_key.reference_text || 'See the linked answer-key document.')}</p>${(row.answer_key.acceptable_answers || []).length ? `<h4>Acceptable alternatives</h4><ul>${row.answer_key.acceptable_answers.map(a=>`<li>${esc(a)}</li>`).join('')}</ul>` : ''}${(row.answer_key.document_refs || []).map((ref,i)=>`<p><a target="_blank" rel="noopener" href="${esc(MisraAPI.setupDocumentUrl(exam.id,ref.job_id,ref.document_index || 0))}">Open reference document ${i+1}</a> · pages ${ref.page_indices.map(p=>p+1).join(', ')}</p>`).join('')}<details><summary>Scoring rules · ${esc(row.rubric.policy?.grading_approach || 'criterion-specific')}</summary><dl class="guide-rules">${Object.entries(row.rubric.policy || {}).filter(([,v])=>v!=null).map(([k,v])=>`<div><dt>${esc(k.replaceAll('_',' '))}</dt><dd>${esc(typeof v==='boolean' ? v ? 'Yes' : 'No' : String(v).replaceAll('_',' '))}</dd></div>`).join('')}</dl></details>${retainedReview(row)}<p>Grading input: ${esc((row.grading_input || 'adaptive').replaceAll('_',' '))}</p><h4>Source grounding</h4><p>${esc(sourceCopy(row))}</p>${row.sources ? `<ul>${(row.source_references || []).map(b=>`<li>${esc(b.title)} · document pages ${b.page_indices.map(n=>n+1).join(', ')}</li>`).join('')}</ul>` : ''}${row.warnings.map(w=>`<p class="notice">${esc(w)}</p>`).join('')}<button type="button" data-guide-question="${esc(row.question_id)}">Edit this part of the guide</button></details>`).join('')}`;
    const selectedSources=data.source_approvals || [];
    $('guide-confirm-label').textContent=selectedSources.length?'I reviewed the marking guide and approve the selected source pages listed below.':'I reviewed the questions, solutions, marking rules and selected sources for this assessment.';
    $('guide-approve').textContent=selectedSources.length?'Approve guide and selected sources':'Approve assessment guide';
    if(selectedSources.length)$('guide-review-content').insertAdjacentHTML('afterbegin',`<section id="guide-source-approvals"><h4>Selected source pages included in this approval</h4><p data-i18n>This same approval publishes the marking guide and these source pages for RAG. No separate chapter approval is needed.</p><ul>${selectedSources.map(source=>`<li><strong dir="auto">${esc(source.title)}</strong> · <span data-i18n>PDF pages</span> ${esc(sourcePages(source.page_indices))}</li>`).join('')}</ul></section>`);
    if(rows.some(row=>row.rubric_status==='approved'||row.rubric_status==='legacy')){
      $('guide-review-content').insertAdjacentHTML('beforeend','<p>Approved too early? Reopen the saved guide to correct it. Previous versions and grades remain traceable.</p><button type="button" id="guide-reopen">Reopen guide for corrections</button>');
      $('guide-reopen').addEventListener('click',async()=>{
        if(!safe()||loading||uncertain)return;
        if(!await MisraWorkspace.confirm('Reopen this guide? Existing text is copied into correction drafts. New grading is suspended until you approve again; previous grades and snapshots stay in history.'))return;
        const current=epoch;busy=true;controls();
        try{const result=await MisraAPI.reopenAssessmentGuide(exam.id,{review_token:data.review_token,confirm_reviewed:true});if(current!==epoch)return;$('guide-approval-state').textContent=result.message;window.MisraLedgerEditors.reset(exam);busy=false;await refresh();window.dispatchEvent(new CustomEvent('misra:ledger-foundations-changed'));}
        catch(error){if(current===epoch){uncertain=true;$('guide-approval-state').textContent=error.message+' Refresh the saved guide before trying again.';}}
        finally{if(current===epoch){busy=false;controls();}}
      });
    }
    controls();
  }
  async function refresh(){
    if(!exam || busy)return;const current=epoch,sequence=++request;loading=true;data=null;$('guide-confirm').checked=false;controls();$('guide-status').textContent='Reading the complete saved guide…';
    try{const value=await MisraAPI.assessmentGuide(exam.id);if(current!==epoch || sequence!==request)return;if(value?.exam_id!==exam.id || !Array.isArray(value.questions) || !Array.isArray(value.errors) || !Array.isArray(value.warnings) || !/^[a-f0-9]{64}$/.test(value.review_token))throw new Error('The guide review response is incomplete. Refresh before approving.');data=value;uncertain=false;$('guide-status').textContent=value.errors.length ? 'Some guide items need attention.' : value.questions.some(needsDraft) ? 'Draft the remaining rubrics before reviewing the whole guide.' : value.pending_count ? 'Saved drafts are ready for whole-assessment review.' : 'Saved guide loaded. Existing grades are unchanged.';render();}
    catch(e){if(current===epoch && sequence===request){$('guide-status').textContent=e.message;$('guide-review-content').innerHTML=`<p role="alert">${esc(e.message)} Refresh saved guide to reconnect.</p>`;}}
    finally{if(current===epoch && sequence===request){loading=false;controls();}}
  }
  async function show(next,questionId){
    if(busy)return;
    if(await window.MisraTeaching?.canLeave()===false)return;
    const current=epoch,sequence=++viewRequest;
    if(!await window.MisraLedgerEditors.saveEdits() || !await window.MisraAssessmentSources.saveDraft({allowPendingSources:true})){window.showToast('Some edits could not be saved. Resolve their error before continuing. Nothing was approved.','error');return;}
    if(current!==epoch || sequence!==viewRequest)return;
    stage=next;$('ledger-setup').dataset.stage=next;if(next!=='questions')$('ledger-setup').dataset.editing='false';$('guide-start').hidden=next!=='start';$('guide-start-over').hidden=next==='start';$('guide-sources-stage').hidden=next!=='sources';$('guide-questions-stage').hidden=next!=='questions';$('guide-review').hidden=next!=='review';
    [['guide-sources-tab','sources'],['author-rubrics','questions'],['guide-review-tab','review']].forEach(([id,value])=>$(id).setAttribute('aria-pressed',String(next===value)));
    if(next==='questions') {await window.MisraLedgerEditors.show('questions',questionId);if(current!==epoch || sequence!==viewRequest)return;focusEditor(Boolean(questionId));} else window.MisraLedgerEditors.hide();
    if(current!==epoch || sequence!==viewRequest)return;
    await refresh();controls();
    if(current===epoch && sequence===viewRequest && next==='questions' && questionId) {
      $('author-back').focus({preventScroll:true});
      $('native-authoring').scrollIntoView({block:'start'});
    }
    return true;
  }
  function updateDrafting(message){
    draftingState=message;
    document.querySelectorAll('[data-guide-draft-status]').forEach(node=>node.textContent=message);
  }
  function stopWaiting(batch,slow=false){
    if(preparation!==batch || batch.detached)return;
    routeScope.cancelTimer(batch.timer);
    batch.detached=true;
    busy=false;
    updateDrafting((slow?'The AI is taking longer than expected. ':'')+
      'You can review now. Question '+batch.number+' may still save a draft. The remaining questions stay unfinished.');
    controls();
    if(!slow)document.querySelector('#guide-review:not([hidden]) [data-guide-open-wait], #guide-outline:not([hidden]) [data-guide-open-wait]')?.focus();
  }
  function showDraftWait(batch){
    const elapsed=Date.now()-batch.started;
    if(elapsed>=preparationWaitMs){stopWaiting(batch,true);return;}
    document.querySelectorAll('[data-guide-draft-elapsed]').forEach(el=>el.textContent='Waiting for AI · '+Math.floor(elapsed/1000)+' s');
    batch.timer=routeScope.later(()=>showDraftWait(batch),1000);
  }
  async function generateMissing({automatic=false,skipIds=[]}={}){
    if(preparation||loading||!data)return;
    if(!safe()){window.showToast('Finish or save your current edits before drafting rubrics.','info');return;}
    const rows=data.questions.filter(row=>needsDraft(row)&&!skipIds.includes(row.question_id));
    if(!rows.length&&skipIds.length){window.showToast('Questions saved without reference material. Add guidance or request an AI draft whenever you are ready.','info');return;}
    if(!rows.length){window.showToast('All questions already have prepared scoring rules. Nothing was changed.','info');await show('review');return;}
    const current=epoch;
    const guide=data;
    if(!automatic&&!await MisraWorkspace.confirm('Prepare scoring rules for '+rows.length+' unfinished question(s) using the saved marking guidance? Already prepared rubrics will be kept. Review the new drafts before approval.',{title:'Prepare scoring rules?',action:'Prepare drafts'}))return;
    if(current!==epoch||guide!==data||preparation||!safe())return;
    const batch={id:'',number:'',started:0,timer:undefined,detached:false};
    preparation=batch;
    $('guide-confirm').checked=false;
    busy=true;controls();
    draftingFailures=[];
    document.querySelectorAll('[data-guide-draft-failures]').forEach(node=>node.replaceChildren());
    let completed=0;
    try{
      for(const row of rows){
        if(current!==epoch||routeScope.signal.aborted||batch.detached)break;
        batch.id=row.question_id;
        batch.number=row.question_number;
        batch.started=Date.now();
        updateDrafting('Drafting question '+row.question_number+' · '+(completed+draftingFailures.length+1)+' of '+rows.length);
        showDraftWait(batch);
        try{
          const result=await MisraAPI.draftMissingRubric(row.question_id,AbortSignal.timeout(draftResponseDeadlineMs));
          if(result?.rubric_version?.status!=='draft'||result.rubric_version.question_id!==row.question_id||
            result.rubric_version.rubric_json?.scoring_contract!=='exact')throw Error('Draft confirmation unavailable.');
          completed++;
        }catch(error){
          if(current!==epoch||routeScope.signal.aborted)return;
          if(!error.status||error.status===504){
            draftingFailures.push({id:row.question_id,number:row.question_number,unconfirmed:true,
              message:'The server did not confirm a draft. Check the saved question before trying again.'});
            break;
          }
          const message=[409,422,502].includes(error.status)&&typeof error.detail==='string'
            ?error.detail:error.detail?.message||'Draft status could not be confirmed. Check saved questions before retrying.';
          draftingFailures.push({id:row.question_id,number:row.question_number,diagnostics:error.detail?.code==='criterion_total_mismatch'?error.detail:null,message:message+(/assigned|sum|total|marks/i.test(message)?' This question is worth '+row.max_score+' marks. Review the total and AI criteria using the button below.':' Open the saved question below to review its answer and AI suggestions.')});
        }finally{routeScope.cancelTimer(batch.timer);}
      }
    }finally{
      if(current===epoch&&!routeScope.signal.aborted){
        preparation=null;
        if(!batch.detached)busy=false;
        updateDrafting((completed===1?'1 rubric saved for review.':completed+' rubrics saved for review.')+
          (draftingFailures.length?' Still to check: '+draftingFailures.map(row=>row.number).join(', ')+'.':''));
        controls();
        if(batch.detached){
          if(safe())await refresh();
        }else{
          window.MisraLedgerEditors.reset(exam);
          window.dispatchEvent(new CustomEvent('misra:ledger-foundations-changed'));
          await refresh();
          if(!draftingFailures.length&&data&&!data.questions.some(needsDraft)){await show('review');$('guide-status').textContent='Scoring rules prepared successfully. Review the criteria and approve the guide to continue to student papers.';}
          else if(draftingFailures.length)$('guide-automation').insertAdjacentHTML('beforeend',`<div class="preparation-fixes" role="alert"><strong>${draftingFailures.length} question(s) need a fix</strong>${draftingFailures.map(row=>`<p>${esc(row.message)}</p><button type="button" ${row.unconfirmed?'data-guide-question':'data-guide-fix'}="${esc(row.id)}">${row.unconfirmed?'Open question ':'Review AI suggestions for question '}${esc(row.number)}</button>`).join('')}</div>`);
        }
      }
    }
  }
  $('guide-sources-tab').addEventListener('click',()=>show('sources'));
  $('author-rubrics').addEventListener('click',()=>show('questions'));
  $('guide-review-tab').addEventListener('click',()=>show('review'));
  $('manage-course-library').addEventListener('click',()=>window.MisraLedgerEditors.show('library'));
  $('ledger-setup').addEventListener('click',e=>{
    if(e.target.closest('[data-guide-stop-wait]')&&preparation)stopWaiting(preparation);
    if(e.target.closest('[data-guide-open-wait]')&&preparation?.detached)show('questions',preparation.id);
  });
  $('ledger-setup').addEventListener('click',e=>{const fix=e.target.closest('[data-guide-fix]');if(fix){show('questions',fix.dataset.guideFix).then(changed=>{if(changed)window.MisraLedgerEditors.previewFix(draftingFailures.find(row=>row.id===fix.dataset.guideFix)?.diagnostics);});return;}if(e.target.closest('[data-guide-generate]')){if(stage==='sources')show('questions').then(changed=>{if(changed)generateMissing();});else generateMissing();return;}const path=e.target.closest('[data-setup-path]');if(path){
      const kind=path.dataset.setupPath;
      show(kind==='scratch'?'questions':'sources').then(changed=>{
        if(!changed)return;
        if(stage!==(kind==='scratch'?'questions':'sources'))return;
        if(kind==='scratch'){$('author-new-question').click();return;}
        const panel=$(kind==='import'?'import-existing-quiz':'quiz-from-lecture');
        if(panel){panel.open=true;panel.scrollIntoView({block:'start',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'});panel.querySelector('input,textarea,button')?.focus({preventScroll:true});}
      });return;
    }const step=e.target.closest('[data-guide-step]'),question=e.target.closest('[data-guide-question]');if(step)show(step.dataset.guideStep);if(question)show('questions',question.dataset.guideQuestion);});
  $('guide-refresh').addEventListener('click',()=>{if(safe())refresh();else window.showToast('Save your current edits before refreshing saved definitions.','error');});
  $('guide-confirm').addEventListener('change',controls);
  $('guide-expand').addEventListener('click',()=>{const open=$('guide-expand').getAttribute('aria-expanded')!=='true';$('guide-review-content').querySelectorAll('.guide-review-question').forEach(el=>el.open=open);$('guide-expand').setAttribute('aria-expanded',String(open));$('guide-expand').textContent=open ? 'Collapse all questions' : 'Expand all questions';});
  $('guide-approval').addEventListener('submit',async e=>{
    e.preventDefault();if($('guide-approve').disabled || !safe())return;const current=epoch,id=exam.id,token=data.review_token;busy=true;controls();$('guide-approval-state').textContent='Approving the complete assessment guide…';
    try{const result=await MisraAPI.approveAssessmentGuide(id,{review_token:token,confirm_reviewed:true,...(data.source_approvals?.length?{approve_selected_sources:true}:{})});if(current!==epoch)return;if(result?.exam_id!==id || !Array.isArray(result.approved_version_ids))throw new Error('Approval response incomplete; reload the saved guide before another request.');$('guide-approval-state').textContent=result.message;window.dispatchEvent(new CustomEvent('misra:ledger-foundations-changed'));busy=false;window.MisraLedgerEditors.reset(exam);await window.MisraAssessmentSources.reload();await refresh();$('guide-approval-state').innerHTML=`<strong>Marking guide approved successfully.</strong> <a class="button primary" href="upload.html?exam_id=${encodeURIComponent(id)}">Next: upload student papers</a>`;$('guide-approval-state').scrollIntoView({block:'center'});}
    catch(error){if(current===epoch){uncertain=true;$('guide-confirm').checked=false;$('guide-approval-state').textContent=`${error.message} Refresh the saved guide before another approval; do not repeat blindly.`;}}
    finally{if(current===epoch){busy=false;controls();}}
  });
  routeScope.listen(window,'misra:assessment-loaded',e=>{++epoch;++request;routeScope.cancelTimer(preparation?.timer);preparation=null;exam={id:e.detail.examId,course_id:e.detail.courseId};busy=loading=uncertain=false;data=null;draftingState='';draftingFailures=[];stage='sources';$('ledger-setup').dataset.stage='sources';$('ledger-setup').dataset.editing='false';$('guide-confirm').checked=false;$('guide-approval-state').textContent='';$('guide-start').hidden=true;$('guide-start-over').hidden=false;$('guide-sources-stage').hidden=false;$('guide-questions-stage').hidden=true;$('guide-review').hidden=true;[['guide-sources-tab',true],['author-rubrics',false],['guide-review-tab',false]].forEach(([id,value])=>$(id).setAttribute('aria-pressed',String(value)));const wanted=MisraWorkspace.currentURL().searchParams.get('rubric_question');refresh().then(()=>{if(wanted&&data?.questions.some(row=>row.question_id===wanted))show('questions',wanted);});});
  routeScope.listen(window,'misra:ledger-foundations-changed',()=>{if(!busy && safe())refresh();});
  routeScope.listen(window,'misra:guide-editor-opened',()=>{++viewRequest;focusEditor(true);});
  routeScope.listen(window,'misra:guide-question-removed',()=>{focusEditor(false);$('guide-confirm').checked=false;$('guide-approval-state').textContent='';$('author-new-question').focus({preventScroll:true});});
  window.MisraAssessmentGuide={show,isBusy:()=>busy,async prepareImported(skipIds=[]){if(await show('questions'))await generateMissing({automatic:true,skipIds});}};
})();
