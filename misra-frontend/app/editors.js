/* Native authoring uses existing version/approval APIs, never mutable run history. */
(function () {
  'use strict';
  const $=id=>document.getElementById(id), esc=value=>MisraUI.escapeHTML(String(value ?? ''));
  const clone=value=>structuredClone(value), lines=value=>String(value || '').split('\n').map(v=>v.trim()).filter(Boolean);
  let exam=null, questions=[], question=null, versions=[], version=null, rubric=null, epoch=0, requestId=0;
  let busy=false, loading=false, dirty=false, loaded=false, uncertain=false, view='', failure='', notice='', mode='adaptive', profile=null, renderKey='', usePreferences=true, preferencesKnown=true, preferenceUserId='', blankDraft='';
  let draftIssue=null,fixInstruction='',fixMode='replace',suggestionBaseMaximum=null;
  let suggestion=null, suggesting=false, aiFields={}, assistError='', manualCriteria=false, contextRevision=0;
  const dismissedHints=new Set();
  const reminderKey=()=>`misra-rubric-survey-later:${preferenceUserId}`;
  function reminder(){return !profile&&!sessionStorage.getItem(reminderKey())?'<aside class="survey-reminder"><div><strong data-i18n>Personalize your marking rules · Optional</strong><p data-i18n>Continue with standard rules, or use your survey preferences.</p><button type="button" data-author-survey>Take survey</button></div><button type="button" data-author-survey-later>Not now</button></aside>':'';}
  function applyProfile(){
    if(!preferencesKnown)throw Error('Could not load marking settings. Reload before creating a draft.');
    if(!profile||!usePreferences)return;
    for(const [key,value] of Object.entries(profile.derived_proposal || {})){
      if(key==='custom_instructions'){if(value&&!rubric.policy[key]?.includes(value))rubric.policy[key]=[rubric.policy[key],value].filter(Boolean).join('\n');}
      else if(value!=null)rubric.policy[key]=value;
    }
  }
  const policyChoices={
    assessment_scope:['Assessment scope',[['paper','Grade from this paper'],['external','Assessed outside MISRA — computer/practical']]],
    grading_approach:['Approach',[['balanced','Balanced'],['lenient','Lenient'],['strict','Strict'],['custom','Custom']]],
    method_credit:['Method credit',[['none','None'],['partial','Partial'],['full_if_valid','Full if valid']]],
    arithmetic_error_policy:['Arithmetic errors',[['single_penalty','Penalize the original error once'],['penalize_each','Penalize each occurrence'],['criterion_specific','Follow each criterion']]],
    units_policy:['Units',[['required_when_applicable','Required when applicable'],['required','Required'],['do_not_penalize','Do not penalize']]],
    notation_policy:['Notation',[['equivalent_allowed','Accept equivalent notation'],['standard_required','Require standard notation'],['do_not_penalize','Do not penalize']]],
    evidence_requirement:['Evidence required',[['key_steps','Key steps'],['final_answer_only','Final answer only'],['complete_reasoning','Complete reasoning'],['custom','Custom']]],
    illegible_response_policy:['Illegible responses',[['manual_review','Instructor review'],['grade_visible_only','Grade visible work only'],['zero','Zero credit']]],
    language_quality_policy:['Language quality',[['criterion_specific','Follow each criterion'],['ignore_unless_assessed','Ignore unless assessed'],['assess','Assess language quality']]],
    error_carried_forward:['Carried-forward errors',[['criterion_specific','Follow each criterion'],['single_penalty','Penalize the original error once'],['penalize_each','Penalize each affected step']]],
    handwritten_syntax_policy:['Handwritten syntax',[['criterion_specific','Follow each criterion'],['accept_unambiguous','Accept unambiguous intent'],['require_correct','Require correct syntax']]]
  };
  const editable=()=>Boolean(rubric && (!version || version.status==='draft'));
  const pendingImport=()=>rubric?.scoring_contract==='needs_exact_scoring'&&!manualCriteria;
  const deletable=()=>!question?.id || Boolean(versions.length && !question.active_rubric_version_id && versions.every(v=>v.status==='draft'&&!v.approved_at&&!v.approved_by));
  const isBusy=()=>busy || MisraAnswerKeys.isBusy() || MisraMaterials.isBusy() || Boolean(window.MisraAssessmentGuide?.isBusy());
  const hasUnsaved=()=>dirty || isBusy() || MisraAnswerKeys.hasUnsaved() || MisraMaterials.hasUnsaved();
  async function canLeave() {
    if(isBusy()) {window.showToast('Wait for the current marking-guide operation to finish.','info');return false;}
    return await MisraAnswerKeys.canLeave() && await MisraMaterials.canLeave() && (!dirty || await MisraWorkspace.confirm('Discard unsaved question or rubric edits?'));
  }
  function reset(value) {
    ++epoch;++requestId;exam=value;questions=[];question=null;versions=[];version=rubric=null;dirty=busy=loading=loaded=uncertain=false;view='';failure=notice=renderKey='';profile=null;
    suggestion=null;draftIssue=null;suggesting=false;aiFields={};assistError='';fixInstruction='';fixMode='replace';suggestionBaseMaximum=null;manualCriteria=false;dismissedHints.clear();
    MisraAnswerKeys.reset();MisraMaterials.reset();$('native-authoring').hidden=true;$('native-library').hidden=true;
    $('rubric-workspace').after($('author-foundations'));
    $('builder-save-slot').replaceChildren();$('author-state').replaceChildren();
    $('author-question').innerHTML='';$('rubric-workspace').innerHTML='';$('answer-key-panel').innerHTML='';$('question-material-host').innerHTML='';$('library-material-host').innerHTML='';
  }
  function normalize(raw,max) {
    const value=clone(raw || {});value.schema_version=2;value.max_score=Number(value.max_score ?? max);
    value.criteria=(value.criteria || []).map(c=>({...c,id:c.id || 'criterion_'+crypto.randomUUID().replaceAll('-','').slice(0,12),title:c.title || c.description || 'Criterion',description:c.description || '',points:Number(c.points),scoring_type:c.scoring_type==='binary'||c.partial_credit_allowed===false?'binary':'scaled',partial_credit_allowed:c.scoring_type==='binary' ? false : c.partial_credit_allowed!==false,performance_levels:c.performance_levels || [],common_errors:c.common_errors || [],alternative_methods:c.alternative_methods || [],required_evidence:c.required_evidence || []}));
    value.policy={...Object.fromEntries(Object.entries(policyChoices).map(([key,[,options]])=>[key,options[0][0]])),alternative_methods_allowed:true,rounding_tolerance_percent:null,custom_instructions:null,...value.policy};
    value.policy.grading_approach=raw?.policy?.grading_approach || raw?.grading_approach || 'balanced';return value;
  }
  function field(id,label,control) {return `<div class="field"><label for="${id}">${label}</label>${control}</div>`;}
  function input(id,value,attrs='') {return `<input id="${id}" value="${esc(Number.isNaN(value)?'':value)}" ${attrs}>`;}
  function select(id,value,options,attrs='') {return `<select id="${id}" ${attrs}>${options.map(([key,title])=>`<option value="${esc(key)}" ${key===value ? 'selected' : ''}>${esc(title)}</option>`).join('')}</select>`;}
  function textarea(id,value,attrs='') {return `<textarea id="${id}" dir="auto" rows="3" ${attrs}>${esc(value)}</textarea>`;}
  const hundredths=value=>Number.isFinite(value)&&Math.abs(value*100-Math.round(value*100))<1e-8 ? Math.round(value*100) : NaN;
  const mark=value=>Number.isFinite(value)?String(Number(value.toFixed(2))):'—';
  function creditLevels(c,i) {
    const binary=c.scoring_type==='binary';
    return field('ac-'+i+'-scoring','Scoring rule',select('ac-'+i+'-scoring',c.scoring_type,[['binary','Full or zero'],['scaled','Defined credit levels']],'data-rubric-edit data-criterion-field="scoring_type" aria-label="Scoring rule for criterion '+(i+1)+'"'))+
      (binary?'<p class="rubric-level-summary" data-binary-marks>'+mark(c.points)+' or 0 marks</p>':'');
  }
  function creditLevelEditor(c,i) {
    if(c.scoring_type==='binary')return '';
    return '<div class="rubric-levels-row" data-credit-row="'+i+'">'+
        '<details class="rubric-levels" data-criterion-details="levels" data-criterion-id="'+esc(c.id)+'"><summary><span data-i18n>Credit levels</span> <span data-level-marks></span></summary>'+
        '<p class="muted">Describe what earns zero, full credit and each intermediate mark.</p>'+
        c.performance_levels.map((level,j)=>
          '<div class="rubric-level-row" data-credit-level>'+
          field('al-'+i+'-'+j+'-points','Exact marks',input('al-'+i+'-'+j+'-points',level.points_earned,'data-rubric-edit data-level-field="points_earned" type="number" min="0" step="0.01"'))+
          field('al-'+i+'-'+j+'-description','Observable work',textarea('al-'+i+'-'+j+'-description',level.description,'data-rubric-edit data-level-field="description"'))+
          (editable()?'<button type="button" data-detail-remove="performance_levels" data-detail-index="'+j+'">Remove level '+(j+1)+'</button>':'')+'</div>').join('')+
        (editable()?'<button type="button" data-detail-add="performance_levels">Add credit level</button>':'')+'</details></div>';
  }
  function creditDetails(c,i){
    return `<details class="author-credit-details" data-criterion-details="evidence"><summary>Evidence and common mistakes</summary>
      ${field('ac-'+i+'-evidence','Required evidence (one per line)',textarea('ac-'+i+'-evidence',c.required_evidence.join('\n'),'data-rubric-edit data-criterion-field="required_evidence"'))}
      <h4>Common mistakes</h4>${c.common_errors.map((error,j)=>`<div class="author-credit-row" data-common-error>${field(`ae-${i}-${j}-description`,'Mistake to look for',textarea(`ae-${i}-${j}-description`,error.description,'data-rubric-edit data-error-field="description"'))}${field(`ae-${i}-${j}-guidance`,'How it affects credit',textarea(`ae-${i}-${j}-guidance`,error.guidance,'data-rubric-edit data-error-field="guidance"'))}${editable() ? `<button type="button" data-detail-remove="common_errors" data-detail-index="${j}">Remove common mistake ${j+1}</button>` : ''}</div>`).join('')}
      ${editable() ? '<button type="button" data-detail-add="common_errors">Add common mistake</button>' : ''}
      ${field(`ac-${i}-alternatives`,'Alternative methods (one per line)',textarea(`ac-${i}-alternatives`,c.alternative_methods.join('\n'),'data-rubric-edit data-criterion-field="alternative_methods"'))}</details>`;
  }
  function suggestionFor(c) {
    return suggestion?.criteria.find(row=>row.id===c.id);
  }
  function invalidateSuggestion(){
    contextRevision++;draftIssue=null;$('rubric-workspace').querySelector('.draft-total-issue')?.remove();
    if(!suggestion)return;
    suggestion=null;draftIssue=null;dismissedHints.clear();
    const host=$('rubric-workspace');
    host.querySelector('.builder-suggestions')?.remove();
    const empty=host.querySelector('.builder-empty');
    if(empty)empty.hidden=false;
    host.querySelectorAll('[data-hint-for]').forEach(hint=>hint.remove());
    $('author-ai-form')?.querySelector('button[type="submit"]').replaceChildren('Generate AI draft');
    $('author-assist-status')?.replaceChildren('The drafting context changed. Generate a fresh suggestion.');
  }
  function fieldHint(c,i,name) {
    const value=suggestionFor(c)?.[name],id='ac-'+i+'-'+name;
    if(!editable()||!value||c[name]?.trim()||dismissedHints.has(id))return '';
    return `<div class="builder-hint" data-hint-for="${id}"><span dir="auto">${esc(value)}</span><button type="button" data-accept-hint="${id}">Use suggestion <kbd>Tab</kbd></button></div>`;
  }
  function criterionText(c,i,name,label,control) {
    return `<div class="builder-suggestible">${field('ac-'+i+'-'+name,label,control)}${fieldHint(c,i,name)}</div>`;
  }
  const quickChoices={
    method_credit:['Credit for correct working',[['none','Final result only'],['partial','Award partial method credit'],['full_if_valid','Full credit for a valid method']]],
    units_policy:['Units',[['required_when_applicable','Require where relevant'],['required','Always require units'],['do_not_penalize','Do not deduct for units']]],
    alternative_methods_allowed:['Other valid methods',[['true','Accept equivalent methods'],['false','Follow the specified method']]],
    arithmetic_error_policy:['Repeated arithmetic errors',[['single_penalty','Deduct once for the original error'],['penalize_each','Deduct for each occurrence'],['criterion_specific','Follow each criterion']]]
  };
  const presetKey=()=>`misra-course-marking-presets:v1:${preferenceUserId || 'local'}:${exam?.course_id || 'unknown'}`;
  function readPresets(){
    try{const items=JSON.parse(localStorage.getItem(presetKey()) || '[]');return Array.isArray(items)?items.filter(p=>typeof p.name==='string' && p.policy && typeof p.policy==='object').slice(0,20):[];}catch(_){return [];}
  }
  function quickHelper(){
    if(!editable())return '';
    const presets=readPresets();
    const prepared=Boolean(question?.id&&!pendingImport());
    const ruleSummary=Object.entries(quickChoices).map(([key,[label,options]])=>`${label}: ${options.find(([v])=>v===String(rubric.policy[key]))?.[1] || 'Follow saved rules'}`).join(' · ');
    return `<section class="teacher-helper ${prepared?'teacher-helper-ready':''}" aria-labelledby="teacher-helper-title">
      <div class="teacher-helper-heading"><div><span class="teacher-eyebrow">${prepared?'MARKING GUIDE ALREADY PREPARED':'LET MISRA DO THE PREPARATION'}</span><h4 id="teacher-helper-title">${prepared?'Your rubric is already here':question?.id?'Create the marking guide with AI':'Start with your question. Let AI help with the rubric.'}</h4><p>${prepared?`${rubric.criteria.length} criteria · ${mark(rubric.max_score)} marks. Review the existing criteria below, or review the whole guide. You do not need to generate another rubric.`:question?.id?'Use the question, reference answer and your marking preferences to prepare an editable draft.':'Enter the wording and marks below. We save an unfinished draft, then guide you to add the reference answer.'}</p></div></div>
      ${manualCriteria&&dirty?'<div class="teacher-helper-actions"><button type="button" class="primary automation-primary" data-quick-save-review>Save criteria &amp; review guide</button></div>':''}
      <p id="quick-helper-status" role="status" class="${assistError?'form-error':''}">${assistError?`<strong>Preparation needs attention.</strong> ${esc(assistError)} <button type="button" data-quick-check-total>Check question marks</button> <button type="button" data-quick-check-answer>Review saved answer</button>`:''}</p>
      ${prepared?'<details class="teacher-regeneration" data-author-section="regeneration"><summary>Optional AI tools · generate a replacement proposal</summary><p>This drafts a new rubric from the question, answer and marking preferences. Your current criteria stay unchanged unless you accept the proposal.</p>':''}
      <div class="teacher-helper-actions"><button type="button" class="${prepared?'':'primary automation-primary'}" data-quick-ai>${suggesting?'Preparing your draft…':prepared?'Generate replacement proposal':suggestion?'Generate a fresh AI draft':assistError?'Retry scoring proposal':question?.id?'Generate my rubric':'Set up this question with AI'}</button><span class="automation-reassurance">You review and approve before grading.</span></div>
      <p class="automation-rule-preview">${esc(quickChoices.units_policy[1].find(([v])=>v===rubric.policy.units_policy)?.[1]||'Saved unit rules')} · ${esc(quickChoices.method_credit[1].find(([v])=>v===rubric.policy.method_credit)?.[1]||'Saved method rules')}${rubric.policy.rounding_tolerance_percent!=null?' · Rounding tolerance '+esc(rubric.policy.rounding_tolerance_percent)+'%':''}</p>
      ${!draftIssue?fixRequestBox():''}
      <details class="teacher-preference-options" data-author-section="quick-preferences"><summary>Adjust marking preferences <span class="muted">· optional</span></summary>
      <p class="quick-rule-summary">${esc(ruleSummary)}${rubric.policy.rounding_tolerance_percent!=null?' · Rounding tolerance: '+esc(rubric.policy.rounding_tolerance_percent)+'%':''}</p>
      <div class="teacher-preferences">${Object.entries(quickChoices).map(([key,[label,options]])=>field('quick-'+key,label,select('quick-'+key,String(rubric.policy[key]),options,`data-quick-policy="${key}"`))).join('')}
      ${field('quick-rounding','Rounding tolerance (%) — optional',input('quick-rounding',rubric.policy.rounding_tolerance_percent,'type="number" min="0" max="100" step="any" placeholder="No extra tolerance" data-quick-policy="rounding_tolerance_percent"'))}</div>
      <p class="muted">A tolerance of 1% allows a small numerical difference. Leave blank to avoid adding a percentage tolerance. Specific credit levels still need review.</p></details>
      <details class="teacher-preset-options" data-author-section="quick-presets"><summary>Reuse or save a course preset <span class="muted">· ${presets.length} saved</span></summary>
      <div class="teacher-presets">${field('quick-preset','Saved presets for this course',select('quick-preset','',[['','Choose a preset'],...presets.map((p,i)=>[String(i),p.name])]))}<button type="button" data-quick-load>Use preset</button><button type="button" data-quick-delete>Delete preset</button>${field('quick-preset-name','Save these rules as',input('quick-preset-name','','maxlength="60" placeholder="e.g. Physics calculations"'))}<button type="button" data-quick-save>Save preset</button></div>
      <p class="field-hint">Presets are stored in this browser for this course. Applying one changes this draft only; it does not update other questions.</p></details>
      <details class="teacher-manual-options" data-author-section="quick-manual"><summary>Prefer to write the rubric yourself?</summary><p>Keep full control of criteria, marks and credit levels.</p><button type="button" data-quick-manual>Open manual rubric editor</button></details>
      ${prepared?'</details>':''}
    </section>`;
  }
  function applyQuickPolicy(policy){
    for(const [key,value] of Object.entries(policy)){
      if(key==='rounding_tolerance_percent' && value!==null && (!Number.isFinite(value)||value<0||value>100))continue;
      if(key!=='rounding_tolerance_percent' && !quickChoices[key]?.[1].some(([v])=>v===String(value)))continue;
      const control=$('ap-'+(key==='alternative_methods_allowed'?'alternatives':key==='rounding_tolerance_percent'?'rounding':key));
      if(control){control.value=value==null?'':String(value);rubric.policy[key]=value;}
    }
    dirty=true;invalidateSuggestion();
  }
  function fixRequestBox(){
    if(!question?.id)return '';
    return `<details class="ai-fix-request" data-author-section="fix-request" ${draftIssue?'open':''}><summary>Suggest a fix with AI</summary><p>Tell the AI what to change. It will propose revised criteria for review; saved rules stay unchanged.</p><label for="rubric-fix-mode">How should the instructions be used?</label><select id="rubric-fix-mode" data-fix-mode><option value="replace" ${fixMode==='replace'?'selected':''}>Replace the criteria using my instructions</option><option value="revise" ${fixMode==='revise'?'selected':''}>Adjust the current criteria</option></select><p class="field-hint">Replace: supply the complete marking guide. Adjust: describe changes to the existing criteria.</p><label for="rubric-fix-instruction">What should be fixed?</label><textarea id="rubric-fix-instruction" data-fix-instruction rows="3" maxlength="20000" placeholder="For example: keep 1 mark for the formula, reduce the units criterion to 0.5, and make the total 4.">${esc(fixInstruction)}</textarea><button type="button" class="primary" data-request-ai-fix>${suggesting?'Preparing your fix…':'Suggest fix'}</button></details>`;
  }
  function draftIssuePanel(){
    if(!draftIssue)return '';
    const difference=Number(draftIssue.difference);
    return `<section class="draft-total-issue" role="alert" aria-labelledby="draft-total-title"><span class="teacher-eyebrow">AI PROPOSAL · NOT SAVED</span><h4 id="draft-total-title">The criteria total is ${mark(Math.abs(difference))} marks ${difference>0?'over':'under'} the question total</h4><p>The question is worth <strong>${mark(draftIssue.max_score)}</strong> marks. The proposed allocations add up to <strong>${mark(draftIssue.criterion_total)}</strong>. No saved marks or criteria were changed.</p><table><thead><tr><th>Proposed criterion</th><th>Marks</th></tr></thead><tbody>${draftIssue.criteria.map(c=>`<tr><td><strong>${esc(c.title)}</strong><p>${esc(c.description)}</p></td><td>${mark(c.points)}</td></tr>`).join('')}</tbody></table><p class="total-equation">${draftIssue.criteria.map(c=>mark(c.points)).join(' + ')} = ${mark(draftIssue.criterion_total)} · required: ${mark(draftIssue.max_score)}</p><p>Check the allocations against your answer key. The total identifies the discrepancy; it does not prove which individual criterion is wrong.</p>${fixRequestBox()}<div class="inline-actions"><button type="button" class="primary" data-load-rejected-criteria>Load these criteria for correction</button><button type="button" data-quick-ai>Ask AI to try again</button><button type="button" data-quick-check-total>Check question marks</button></div></section>`;
  }
  function builderAssist(isNew){
    if(isNew)return '<aside class="builder-assist"><h4>Assistant</h4><p>Save this question to draft from an answer key.</p></aside>';
    return `<aside class="builder-assist" aria-label="Rubric assistant">
      <h4>Assistant</h4>
      <form id="author-ai-form"><button type="submit" class="primary" ${editable()?'hidden':''}>${suggesting?'Drafting…':suggestion?'Generate again':assistError?'Retry AI draft':'Generate AI draft'}</button>
      <p id="author-assist-status" role="status" class="${assistError?'form-error':''}">${esc(assistError || (suggesting?'Reading the question and key…':suggestion?'Suggestions ready in the canvas.':'Draft scoring criteria from the question and answer key.'))}</p>
      <details data-author-section="ai"><summary>Give AI an instruction</summary>
      ${field('author-ai-method','Expected method',input('author-ai-method',aiFields.expected_method,'name="expected_method" maxlength="2000"'))}
      ${field('author-ai-notes','Drafting notes',textarea('author-ai-notes',aiFields.instructor_notes,'name="instructor_notes" maxlength="4000"'))}</details></form>
    </aside>`;
  }
  function builderPreview(){
    if(!suggestion)return '';
    const canFill=pendingImport();
    return `<section class="builder-suggestions" aria-labelledby="builder-proposal-title">
      <header><div><h4 id="builder-proposal-title">AI proposal</h4><p>${suggestion.criteria.length} criteria · ${mark(suggestion.max_score)} marks</p>${suggestion.max_score!==rubric.max_score?`<p class="notice">Your instructions request ${mark(suggestion.max_score)} marks instead of ${mark(rubric.max_score)}. Use all suggested criteria to apply the new draft total together, then review before approval.</p>`:''}</div><button type="button" data-dismiss-proposal aria-label="Dismiss AI proposal">Dismiss</button></header>
      <ol>${suggestion.criteria.map((c,i)=>`<li><div><strong dir="auto">${esc(c.title)}</strong><p dir="auto">${esc(c.description)}</p>
      ${c.scoring_type==='scaled'?`<details><summary>See exact credit levels</summary><ul>${c.performance_levels.map(level=>`<li><strong>${mark(level.points_earned)}</strong> <span dir="auto">${esc(level.description)}</span></li>`).join('')}</ul></details>`:''}</div><span class="builder-proposal-mark">${mark(c.points)}</span>
      ${editable()?`<button type="button" data-apply-criterion="${i}" ${suggestion.max_score!==rubric.max_score?'disabled title="Apply all criteria together when changing the total"':''}>${rubric.criteria.some(row=>row.id===c.id)?'Replace criterion':'Add this criterion'}</button>`:''}</li>`).join('')}</ol>
      <div class="builder-accept"><button type="button" class="primary" data-apply-rubric ${canFill?'aria-describedby="builder-tab-hint"':''}>Use all suggested criteria</button>${canFill?'<span id="builder-tab-hint"><kbd>Tab</kbd> to accept</span>':''}</div>
    </section>`;
  }
  function builderIndex(){
    return `<nav class="builder-index" aria-label="Questions"><h4>Questions <span>${questions.length}</span></h4><div>${questions.map(q=>
      `<button type="button" data-builder-question="${esc(q.id)}" ${q.id===question?.id?'aria-current="step"':''}><span dir="auto">Question ${esc(q.question_number)}</span><small>${esc(q.max_score)} marks</small></button>`).join('')}</div></nav>`;
  }
  function criterionRow(c,i){
    const remove=editable()?'<button class="author-remove" type="button" data-author-remove="'+i+'">Remove criterion '+(i+1)+'</button>':'';
    return `<article class="builder-criterion" data-author-criterion="${i}" data-criterion-panel="${esc(c.id)}">
      <div class="builder-criterion-top">
        ${criterionText(c,i,'title','Criterion',input('ac-'+i+'-title',c.title,'data-rubric-edit data-criterion-field="title" maxlength="160" dir="auto" aria-label="Criterion '+(i+1)+' name"'))}
        ${field('ac-'+i+'-points','Max marks',input('ac-'+i+'-points',c.points,'data-rubric-edit data-criterion-field="points" type="number" min="0.01" step="0.01" aria-label="Max marks for criterion '+(i+1)+'"'))}
      </div>
      ${criterionText(c,i,'description','What earns credit',textarea('ac-'+i+'-description',c.description,'data-rubric-edit data-criterion-field="description" aria-label="What earns credit for criterion '+(i+1)+'"'))}
      <div class="builder-criterion-rule">${creditLevels(c,i)}</div>
      ${creditLevelEditor(c,i)}
      <footer>${creditDetails(c,i)}${remove}</footer>
    </article>`;
  }
  function setControls() {
    $('author-foundations').disabled=busy || loading;
    $('author-question').disabled=busy || loading || uncertain || !questions.length;$('author-new-question').disabled=busy || loading || uncertain;$('author-reload').disabled=busy || loading;
    const saveButton=$('builder-save-slot').querySelector('button');
    if(saveButton)saveButton.disabled=busy||loading||uncertain;
    $('rubric-workspace').setAttribute('aria-busy',String(busy));
    $('rubric-workspace').querySelectorAll('button,input,select,textarea').forEach(el=>{
      if(!el.closest('#author-foundations'))el.disabled=busy || uncertain || (el.hasAttribute('data-apply-criterion') && suggestion?.max_score!==rubric.max_score) || (el.hasAttribute('data-rubric-edit') && !editable()) || (el.hasAttribute('data-author-delete')&&!deletable());
    });
  }
  function updateState() {
    const summary=$('rubric-workspace').querySelector('.automation-rule-preview');
    if(summary&&rubric){summary.textContent=[quickChoices.units_policy[1].find(([v])=>v===rubric.policy.units_policy)?.[1]||'Saved unit rules',quickChoices.method_credit[1].find(([v])=>v===rubric.policy.method_credit)?.[1]||'Saved method rules',rubric.policy.rounding_tolerance_percent!=null?'Rounding tolerance '+rubric.policy.rounding_tolerance_percent+'%':null].filter(Boolean).join(' · ');}
    $('author-state')?.replaceChildren(document.createTextNode(uncertain ? 'Change not confirmed. Reload questions before another write.' : dirty ? 'Unsaved changes — not used for grading' : !question?.id ? 'New question — not saved' : notice || (version?.status==='approved' ? 'Approved version is read-only. Create a draft to change future grading.' : 'Saved draft — not used for grading')));
    const total=rubric.criteria.reduce((sum,c)=>sum+hundredths(c.points),0);
    const assigned=$('author-total'),totalText=`${mark(total/100)} / ${mark(rubric.max_score)} marks assigned${Number.isFinite(total)&&Number.isFinite(hundredths(rubric.max_score))&&total!==hundredths(rubric.max_score)?' · '+mark(Math.abs(total-hundredths(rubric.max_score))/100)+' '+(total>hundredths(rubric.max_score)?'over':'under'):''}`;
    assigned?.classList.toggle('form-error',total!==hundredths(rubric.max_score));
    if(assigned&&assigned.textContent!==totalText)assigned.textContent=totalText;
    $('rubric-workspace').querySelectorAll('[data-binary-marks]').forEach(label=>{
      const c=rubric.criteria[Number(label.closest('[data-author-criterion]').dataset.authorCriterion)];
      label.textContent=mark(c.points)+' or 0 marks';
    });
    $('rubric-workspace').querySelectorAll('[data-level-marks]').forEach(label=>{
      const c=rubric.criteria[Number(label.closest('[data-credit-row]').dataset.creditRow)];
      const marks=c.performance_levels.map(level=>level.points_earned).filter(Number.isFinite).sort((a,b)=>b-a);
      const text=marks.length?'· '+marks.map(mark).join(', '):'';
      if(label.textContent!==text)label.textContent=text;
    });
  }
  function render() {
    const host=$('rubric-workspace'),foundations=$('author-foundations');
    host.after(foundations);
    foundations.hidden=loading||!rubric||!question?.id;
    $('builder-save-slot').innerHTML=loading||!rubric?'':editable()
      ?'<button type="button" class="primary" data-author-save>Save draft</button>'
      :'<button type="button" class="primary" data-author-draft>Create editable draft</button>';
    if(loading||!rubric)$('author-state').replaceChildren();
    if(loading) {host.innerHTML='<p role="status">Loading approved definitions and drafts…</p>';setControls();return;}
    if(!rubric) {host.innerHTML=`${failure ? `<p role="alert" class="form-error">${esc(failure)}</p>` : reminder()+'<p>Add a question to start your marking guide.</p>'}`;setControls();return;}
    const key=question?.id || 'new';
    const detailKey=el=>el.dataset.authorSection || (el.dataset.criterionDetails ? el.dataset.criterionDetails+':'+(el.dataset.criterionId||el.closest('[data-criterion-panel]').dataset.criterionPanel) : el.querySelector('summary')?.textContent.split('·')[0].trim());
    const opened=renderKey===key ? new Map([...host.querySelectorAll('details')].map(el=>[detailKey(el),el.open])) : null;
    renderKey=key;
    const nextCorrection=version&&versions.filter(v=>v.version_number>version.version_number&&v.rubric_json?.question_definition).sort((a,b)=>a.version_number-b.version_number)[0]?.rubric_json.question_definition;
    const isNew=!question?.id,definition=rubric.question_definition||nextCorrection?.previous||{...question,language:question.language||'en'};
    const needsDraft=pendingImport();
    host.innerHTML=`<p id="author-error" role="alert" class="form-error" ${failure ? '' : 'hidden'}>${esc(failure)}</p>
      ${quickHelper()}${draftIssuePanel()}<div class="builder-grid">${builderIndex()}<div class="builder-main">
      <section class="builder-question-card" aria-labelledby="builder-question-title"><h4 id="builder-question-title">Question details</h4>
      <div class="author-grid">${field('author-number','Question number',input('author-number',definition.question_number,'data-rubric-edit required maxlength="20"'))}${field('author-max','Total marks',input('author-max',rubric.max_score,'data-rubric-edit type="number" min="0.01" step="0.01" max="9999.99" required'))}</div>
      <div class="field author-question-stem"><label for="author-question-text">Question text</label>${textarea('author-question-text',definition.question_text,'maxlength="20000" data-rubric-edit required')}</div></section>
      ${rubric.question_definition?`<details class="author-section"><summary>Previously used question details</summary><p dir="auto">${esc(rubric.question_definition.previous.question_number)}</p><p dir="auto" style="white-space:pre-wrap">${esc(rubric.question_definition.previous.question_text)}</p></details>`:''}
      ${builderPreview()}
      ${needsDraft?
        `<section class="builder-empty" ${suggestion?'hidden':''}><h4>Scoring criteria</h4><p>Draft from the answer key, then review the marks here.</p><button type="button" data-manual-criteria>Edit criteria manually</button></section>`:`
      <details class="author-criteria manual-rubric-details" data-author-section="manual-rubric" ${manualCriteria?'open':''}><summary>Detailed criteria &amp; credit levels <span class="muted">· edit manually</span></summary><div aria-labelledby="author-criteria-title"><header class="author-criteria-heading"><h4 id="author-criteria-title" tabindex="-1">Scoring criteria</h4><output id="author-total"></output></header>
      <div class="builder-criteria">${rubric.criteria.map(criterionRow).join('')}</div>
      <div class="rubric-builder-actions">${editable() ? '<button type="button" data-author-add>Add criterion</button>' : ''}</div></div></details>`}
      <details class="author-section author-options" data-author-section="options"><summary>Question settings</summary>${field('author-language','Language',select('author-language',definition.language,[['en','English'],['ar','Arabic'],['mixed','Mixed']],'data-rubric-edit'))}
      ${profile && editable() ? `<div class="author-section"><h4>Your saved marking preferences</h4><p>Use your approved profile as a starting point for this draft, then review the scoring rules.</p><button type="button" data-author-profile>Use my approved profile</button></div>` : ''}<details class="author-section" data-author-section="policy"><summary>Scoring policy · ${esc(rubric.policy.grading_approach)}</summary><p>These rules apply to future grading after approval. External practical work is excluded from paper totals.</p><div class="author-grid">${Object.entries(policyChoices).map(([key,[label,options]])=>field('ap-'+key,label,select('ap-'+key,rubric.policy[key],options,`data-rubric-edit data-policy-field="${key}"`))).join('')}${field('ap-alternatives','Allow alternative methods',select('ap-alternatives',String(rubric.policy.alternative_methods_allowed),[['true','Yes'],['false','No']],'data-rubric-edit data-policy-field="alternative_methods_allowed"'))}${field('ap-rounding','Rounding tolerance (%) — optional',input('ap-rounding',rubric.policy.rounding_tolerance_percent,'type="number" min="0" max="100" step="any" data-rubric-edit data-policy-field="rounding_tolerance_percent"'))}</div>${field('ap-custom','Custom instructions',textarea('ap-custom',rubric.policy.custom_instructions,'data-rubric-edit data-policy-field="custom_instructions"'))}</details>
      <details class="author-section"><summary>Retained reference context &amp; notes</summary><p>Legacy reference fields are preserved. Independently approved answer keys are managed below.</p>${['reference_context','notes','acceptable_answers'].map(key=>field('ar-'+key,key.replaceAll('_',' '),textarea('ar-'+key,key==='acceptable_answers' ? (rubric[key] || []).join('\n') : rubric[key],`data-rubric-edit data-reference-field="${key}"`))).join('')}</details>
      ${!isNew ? `<details class="author-section"><summary>Grading input · ${esc(mode.replaceAll('_',' '))}</summary><p>This routing setting is saved separately from rubric approval; historical runs keep their evidence snapshots.</p>${field('author-mode','Evidence source',select('author-mode',mode,[['adaptive','Adaptive'],['image_text_required','Image + text required'],['text_only','Text only']]))}<button type="button" data-author-mode>Save grading input</button></details>
      <details class="author-section"><summary>Rubric version history · ${versions.length}</summary>${versions.map(v=>`<div class="version-row"><button type="button" data-author-version="${esc(v.id)}">Version ${v.version_number} · ${esc(v.status)}</button><span>${esc(v.change_summary)}</span></div>`).join('')}</details>` : ''}
      <button type="button" class="author-delete" data-author-delete ${!deletable()?'disabled aria-describedby="question-delete-help"':''}>${isNew?'Discard question':'Delete question'}</button>
      ${!deletable()?'<p id="question-delete-help" class="muted">Only unused draft questions can be deleted.</p>':''}
      ${reminder()}</details></div>${builderAssist(isNew)}</div>`;
    host.querySelector('.builder-assist').append(foundations);
    $('author-key-section').hidden=isNew;$('author-question-sources').hidden=isNew;
    if(opened) host.querySelectorAll('details').forEach(el=>{if(opened.has(detailKey(el))) el.open=opened.get(detailKey(el));});
    updateState();setControls();
  }
  function sync() {
    if(!editable()) return;
    const aiForm=$('author-ai-form');if(aiForm)aiFields=Object.fromEntries([...new FormData(aiForm)].filter(([,v])=>String(v).trim()));
    const definition={question_number:$('author-number').value.trim(),question_text:$('author-question-text').value.trim(),language:$('author-language').value};
    if(!question.id)Object.assign(question,definition);
    else {const previous={question_number:question.question_number,question_text:question.question_text||'',language:question.language||'en'};if(rubric.question_definition||Object.keys(definition).some(key=>definition[key]!==previous[key]))rubric.question_definition={...definition,previous:rubric.question_definition?.previous||previous};}
    rubric.max_score=$('author-max').value==='' ? NaN : Number($('author-max').value);
    $('rubric-workspace').querySelectorAll('[data-author-criterion]').forEach(row=>{
      const c=rubric.criteria[Number(row.dataset.authorCriterion)];
      row.querySelectorAll('[data-criterion-field]').forEach(el=>{const key=el.dataset.criterionField;c[key]=key==='points' ? el.value==='' ? NaN : Number(el.value) : ['required_evidence','alternative_methods'].includes(key) ? lines(el.value) : el.value;});
      const levels=row.querySelector('[data-credit-row]');
      if(levels)c.performance_levels=[...levels.querySelectorAll('[data-credit-level]')].map((level,i)=>{
        const input=level.querySelector('[data-level-field="points_earned"]'),points=input.value===''?NaN:Number(input.value);
        return {label:c.performance_levels[i]?.label||'',points_earned:points,description:level.querySelector('[data-level-field="description"]').value.trim()};
      });
      c.common_errors=[...row.querySelectorAll('[data-common-error]')].map(error=>Object.fromEntries([...error.querySelectorAll('[data-error-field]')].map(el=>[el.dataset.errorField,el.value.trim()])));
      c.partial_credit_allowed=c.scoring_type==='scaled';
    });
    $('rubric-workspace').querySelectorAll('[data-policy-field]').forEach(el=>{const key=el.dataset.policyField;rubric.policy[key]=key==='rounding_tolerance_percent' ? el.value==='' ? null : Number(el.value) : key==='alternative_methods_allowed' ? el.value==='true' : el.value || null;});
    $('rubric-workspace').querySelectorAll('[data-reference-field]').forEach(el=>rubric[el.dataset.referenceField]=el.dataset.referenceField==='acceptable_answers' ? lines(el.value) : el.value || null);
  }
  function validate() {
    sync();
    const maximum=hundredths(rubric.max_score);
    if(!Number.isFinite(maximum)||maximum<=0||maximum>999999)throw Error('Enter total marks between 0.01 and 9999.99 with up to two decimal places.');
    if(!rubric.criteria.length||rubric.criteria.some(c=>!c.title.trim()||!c.description.trim()||!(hundredths(c.points)>0)))throw Error('Each criterion needs a title, observable credit description and positive marks with up to two decimal places.');
    const total=rubric.criteria.reduce((sum,c)=>sum+hundredths(c.points),0);
    if(total!==maximum)throw Error('Criteria total '+mark(total/100)+', but this question is worth '+mark(rubric.max_score)+'.');
    for(const c of rubric.criteria){
      const marks=c.performance_levels.map(level=>hundredths(level.points_earned));
      if(c.scoring_type==='scaled'&&(marks.length<3||new Set(marks).size!==marks.length||!marks.includes(0)||!marks.includes(hundredths(c.points))||c.performance_levels.some((level,i)=>!level.description.trim()||!(marks[i]>=0&&marks[i]<=hundredths(c.points))))){
        throw Error('Credit levels for '+c.title+' need zero, full and at least one intermediate mark. Give each level a distinct exact mark and observable description.');
      }
      if(c.common_errors.some(e=>!e.description.trim()||!e.guidance.trim()))throw Error('Every common mistake needs a description and credit guidance.');
    }
    if(rubric.policy.grading_approach==='custom' && !rubric.policy.custom_instructions?.trim()) throw new Error('Add instructions for the custom grading policy.');
    if(!($('author-number').value.trim()) || !$('author-question-text').value.trim()) throw new Error('Enter the question number and complete wording.');
  }
  function saveCriterion(c) {
    if(c.scoring_type==='binary')return {...c,performance_levels:c.performance_levels.filter(level=>[0,c.points].includes(level.points_earned))};
    const used=new Set(c.performance_levels.map(level=>level.label?.trim().toLowerCase()).filter(Boolean));
    return {...c,performance_levels:c.performance_levels.map(level=>{
      if(level.label?.trim())return level;
      const base=mark(level.points_earned)+' marks';
      let label=base,suffix=1;
      while(used.has(label.toLowerCase()))label=base+' ('+(++suffix)+')';
      used.add(label.toLowerCase());
      return {...level,label};
    })};
  }
  async function definitions(id) {
    const current=epoch,sequence=++requestId;loading=true;failure=notice='';suggestion=null;draftIssue=null;aiFields={};assistError='';fixInstruction='';fixMode='replace';suggestionBaseMaximum=null;manualCriteria=false;dismissedHints.clear();render();
    try {
      const [active,list,routing]=await Promise.all([MisraAPI.rubric(id).catch(e=>{if(e.status===409) return {rubric:{}};throw e;}),MisraAPI.rubricVersions(id),MisraAPI.gradingPolicy(id).catch(e=>{if(e.status===404) return null;throw e;})]);
      if(current!==epoch || sequence!==requestId) return;
      if(!Array.isArray(list)) throw new Error('Invalid version history; reload before editing.');
      versions=list;uncertain=false;version=list.find(v=>v.status==='draft') || list.find(v=>v.id===active.rubric_version_id) || list.find(v=>v.status==='approved') || null;
      rubric=normalize(version?.rubric_json || active.rubric,question.max_score);mode=routing?.mode || 'adaptive';dirty=false;
    } catch(e) {if(current===epoch && sequence===requestId) {rubric=null;failure=e.message;}}
    finally {if(current===epoch && sequence===requestId) {loading=false;render();}}
  }
  async function choose(id,unguarded=false) {
    if(!unguarded && !await saveEdits()) {$('author-question').value=question?.id || '';return;}
    question=questions.find(q=>q.id===id);if(!question) return;
    $('author-question').value=id;MisraMaterials.reset();MisraAnswerKeys.reset();
    $('answer-key-panel').innerHTML='<p role="status">Loading this question’s answer key…</p>';
    $('question-material-host').innerHTML='<p role="status">Loading this question’s sources…</p>';
    const current=epoch;await definitions(id);if(current!==epoch || question?.id!==id || view!=='questions') return;
    const keys=MisraAnswerKeys.load(exam.id,id);MisraAnswerKeys.mount($('answer-key-panel'));await keys;
    if(current!==epoch || question?.id!==id || view!=='questions') return;
    await MisraMaterials.load(exam.course_id,id,rubric?.criteria || []);if(current===epoch && question?.id===id && view==='questions') MisraMaterials.mount($('question-material-host'));
  }
  async function load(preferred) {
    const current=epoch;loading=true;loaded=false;render();setControls();
    try {const list=await MisraAPI.questions(exam.id);if(current!==epoch || view!=='questions') return;if(!Array.isArray(list)) throw new Error('Question list is incomplete. Reload before editing.');questions=list;loaded=true;
      $('author-question').innerHTML=list.map(q=>`<option value="${esc(q.id)}">Question ${esc(q.question_number)} · ${esc(q.max_score)} marks</option>`).join('');
      const user=await (window.MisraCurrentUser || MisraAPI.currentUser());preferenceUserId=user.id;
      profile=await MisraAPI.instructorPreferenceVersions();if(current!==epoch || view!=='questions') return;
      if(!Array.isArray(profile))throw Error('Could not load marking preferences. Reload to retry.');
      profile=profile.find(v=>v.status==='approved') || null;usePreferences=true;preferencesKnown=true;
      if(profile){try{const settings=await MisraAPI.accountSettings();if(typeof settings?.use_marking_preferences!=='boolean')throw Error('Could not read saved marking settings. Reload to retry.');if(current!==epoch)return;usePreferences=settings.use_marking_preferences;}catch(e){if(current!==epoch)return;preferencesKnown=false;failure=e.message;}}
      loading=false;if(list.length) await choose(list.some(q=>q.id===preferred) ? preferred : list[0].id,true);else {rubric=null;question=null;render();setControls();}
    } catch(e) {if(current===epoch) {loading=false;failure=e.message;render();setControls();}}
  }
  async function show(next='questions',preferred) {
    if(!exam) return;
    if(view===next && (next==='library' || loaded && (!preferred || preferred===question?.id))) return;
    if(view && view!==next && !await canLeave()) return;
    if(view!==next) {++requestId;loading=false;MisraMaterials.reset();MisraAnswerKeys.reset();dirty=false;}
    const changed=view!==next;
    view=next;$('native-authoring').hidden=next!=='questions';$('native-library').hidden=next!=='library';
    $('ledger-setup-checks').open=false;document.querySelector('.source-defaults').open=false;
    $('author-rubrics').setAttribute('aria-pressed',String(next==='questions'));$('manage-course-library').setAttribute('aria-pressed',String(next==='library'));
    if(next==='library') {MisraMaterials.mount($('library-material-host'));await MisraMaterials.load(exam.course_id,null,[]);}
    else if(!loaded || !rubric) await load(preferred);else if(changed || preferred && preferred!==question?.id) await choose(preferred || question?.id,true);
  }
  async function action(fn) {
    if(isBusy() || loading) return;
    const current=epoch;busy=true;failure='';setControls();
    try {await fn(current);}
    catch(e) {if(current===epoch) {failure=e.message;window.showToast(e.message,'error');}}
    finally {if(current===epoch) {busy=false;render();}}
  }
  async function save(approve) {
    if(!editable() || uncertain) return;
    if(rubric.scoring_contract==='needs_exact_scoring'&&!manualCriteria){
      window.showToast('Generate scoring criteria or open manual editing before saving this question.','info');return;
    }
    try {validate();}catch(e) {failure=e.message;$('author-error').hidden=false;$('author-error').innerHTML=esc(failure)+(question?.id?' <button type="button" data-quick-ai>Suggest corrected criteria from the saved answer</button>':'');$('author-error').scrollIntoView({block:'center'});window.showToast(e.message,'error');return;}
    if(approve && !await MisraWorkspace.confirm('Approve this rubric and scoring policy for future grading? Historical runs are unchanged. Answer keys and source approvals are separate.')) return;
    const payloadRubric={...rubric,scoring_contract:'exact',criteria:rubric.criteria.map(saveCriterion)};
    await action(async current=>{
      if(!question.id) {
        const body={approve_initial_rubric:false,scoring_contract:'exact',question_number:question.question_number,question_text:question.question_text,max_score:rubric.max_score,language:question.language,criteria:payloadRubric.criteria,policy:rubric.policy,grading_approach:rubric.policy.grading_approach,acceptable_answers:rubric.acceptable_answers,notes:rubric.notes,reference_context:rubric.reference_context};
        let result;
        try {result=await MisraAPI.createQuestion(exam.id,body);if(!result?.id && !result?.question?.id) throw new Error('Question response is incomplete.');}
        catch(e) {if(!e.status || e.status>=500) uncertain=true;throw e;}
        if(current!==epoch) return;dirty=false;loaded=false;notice='Question saved as a draft. Approve its marking foundations separately.';busy=false;await load(result.question?.id || result.id);
      } else {
        const expectedDefinition=rubric.question_definition&&clone(rubric.question_definition);
        const saved=version?await MisraAPI.updateRubric(version.id,{rubric:payloadRubric,change_summary:'Edited in assessment workspace.'}):
          await MisraAPI.createRubricVersion(question.id,{rubric:payloadRubric,source:'manual',change_summary:'Edited in assessment workspace.'});
        if(current!==epoch)return;
        if(saved?.rubric_json?.scoring_contract!=='exact')throw Error('The API did not confirm exact scoring. Restart the API before approving the rubric.');
        if(expectedDefinition){const actual=saved.rubric_json.question_definition,keys=['question_number','question_text','language'];if(!actual||keys.some(key=>actual[key]!==expectedDefinition[key]||actual.previous?.[key]!==expectedDefinition.previous[key]))throw Error('The API did not save the question detail correction. Restart the API with the updated code, then retry. Your edits remain here.');}
        version=saved;rubric=normalize(version.rubric_json,question.max_score);dirty=false;notice='Draft saved — not used for grading.';
        if(approve) {try {await MisraAPI.approveRubric(version.id);}catch(e) {if(!e.status || e.status>=500) uncertain=true;throw e;}if(current!==epoch) return;version={...version,status:'approved'};notice='Rubric approved for future grading. Historical results are unchanged.';window.dispatchEvent(new CustomEvent('misra:rubric-approved'));}
        const list=await MisraAPI.rubricVersions(question.id);if(current!==epoch) return;versions=list;
      }
      window.dispatchEvent(new CustomEvent('misra:ledger-foundations-changed'));
    });
  }
  async function removeQuestion(){
    if(isBusy()||loading||uncertain||!deletable())return;
    const saved=Boolean(question?.id);
    const prompt=saved?'Delete this question and its draft guide? Unsaved edits will be discarded.':'Discard this unsaved question?';
    if(!await MisraWorkspace.confirm(MisraLocale.text(prompt)))return;
    let removed=false;
    await action(async current=>{
      if(saved){try{await MisraAPI.deleteQuestion(question.id);}catch(e){if(!e.status||e.status>=500)uncertain=true;throw e;}}
      if(current!==epoch)return;
      removed=true;dirty=false;MisraAnswerKeys.reset();MisraMaterials.reset();
      question=version=rubric=null;loaded=false;versions=[];blankDraft='';
      await load();
    });
    if(removed){window.showToast(MisraLocale.text(saved?'Question deleted.':'Unsaved question discarded.'),'success');window.dispatchEvent(new CustomEvent('misra:guide-question-removed'));window.dispatchEvent(new CustomEvent('misra:ledger-foundations-changed'));}
  }
  $('author-question').addEventListener('change',e=>choose(e.target.value));
  $('author-reload').addEventListener('click',async()=>{if(await canLeave()) {MisraMaterials.reset();MisraAnswerKeys.reset();load(question?.id);}});
  $('author-new-question').addEventListener('click',async()=>{
    if(!await canLeave()) return;if(!preferencesKnown){window.showToast('Reload marking settings before creating a draft.','error');return;}window.dispatchEvent(new CustomEvent('misra:guide-editor-opened'));MisraMaterials.reset();MisraAnswerKeys.reset();suggestion=null;draftIssue=null;aiFields={};dismissedHints.clear();question={question_number:String(questions.length+1),question_text:'',language:'en'};version=null;versions=[];rubric=normalize({criteria:[{id:'criterion_'+crypto.randomUUID().replaceAll('-','').slice(0,12),title:'',description:'',points:1,scoring_type:'binary',partial_credit_allowed:false}]},1);applyProfile();blankDraft=JSON.stringify({question,rubric});dirty=false;failure='';notice=profile&&usePreferences?'Survey preferences applied. Review before approval.':'';render();$('author-question').value='';$('author-question-text').focus();
  });
  $('setup-overview').addEventListener('click',e=>{const b=e.target.closest('[data-author-question]');if(b) show('questions',b.dataset.authorQuestion);});
  $('rubric-workspace').addEventListener('change',e=>{
    if(!e.target.matches('[data-quick-policy]')||!editable()||isBusy())return;
    const key=e.target.dataset.quickPolicy,value=e.target.value;
    sync();applyQuickPolicy({[key]:key==='rounding_tolerance_percent'?(value===''?null:Number(value)):key==='alternative_methods_allowed'?value==='true':value});
    updateState();
  });
  $('rubric-workspace').addEventListener('input',e=>{
    if(e.target.matches('[data-fix-mode]')){fixMode=e.target.value;return;}
    if(e.target.matches('[data-fix-instruction]')){fixInstruction=e.target.value;return;}
    if(!editable()||!e.target.matches('[data-rubric-edit]'))return;
    sync();dirty=true;updateState();
    if(e.target.dataset.policyField){const quick=$('quick-'+e.target.dataset.policyField);if(quick)quick.value=e.target.value;}
    if(['author-question-text','author-max','author-language'].includes(e.target.id)||e.target.dataset.policyField)invalidateSuggestion();
    const key=e.target.dataset.criterionField;
    if(!['title','description'].includes(key))return;
    const row=e.target.closest('[data-author-criterion]'),i=Number(row.dataset.authorCriterion);
    const adjacent=e.target.parentElement.nextElementSibling;
    if(adjacent?.dataset.hintFor===e.target.id)adjacent.remove();
    if(!e.target.value.trim())e.target.parentElement.insertAdjacentHTML('afterend',fieldHint(rubric.criteria[i],i,key));
  });
  $('answer-key-panel').addEventListener('input',invalidateSuggestion);
  $('answer-key-panel').addEventListener('change',invalidateSuggestion);
  $('answer-key-panel').addEventListener('misra:key-context-changed',invalidateSuggestion);
  $('rubric-workspace').addEventListener('change',e=>{
    if(!editable()||!e.target.matches('[data-criterion-field="scoring_type"]'))return;
    const i=Number(e.target.closest('[data-author-criterion]').dataset.authorCriterion);
    sync();
    const c=rubric.criteria[i];
    if(c.scoring_type==='scaled'&&!c.performance_levels.length)c.performance_levels=[
      {label:'Zero',points_earned:0,description:''},{label:'Intermediate',points_earned:NaN,description:''},
      {label:'Full',points_earned:c.points,description:c.description}
    ];
    dirty=true;render();$(`ac-${i}-scoring`).focus();
    const levels=$('rubric-workspace').querySelector(`[data-credit-row="${i}"] .rubric-levels`);
    if(levels)levels.open=true;
  });
  $('builder-save-slot').addEventListener('click',e=>{
    const target=e.target.closest('button');
    if(!target||isBusy())return;
    if(target.hasAttribute('data-author-save'))save(false);
    if(target.hasAttribute('data-author-draft'))action(async current=>{
      if(rubric.question_definition)rubric.question_definition.previous={question_number:question.question_number,question_text:question.question_text||'',language:question.language||'en'};
      const value=await MisraAPI.createRubricVersion(question.id,{rubric,source:'manual',apply_instructor_preferences:true,change_summary:'Instructor editing draft; saved account preference defaults requested.'});
      if(current!==epoch)return;
      version=value;rubric=normalize(value.rubric_json,question.max_score);versions.unshift(value);
      notice=profile&&usePreferences?'Survey preferences applied. Review before approval.':'Editable draft created. Review before approval.';
    });
  });
  $('rubric-workspace').addEventListener('click',async e=>{
    const target=e.target.closest('button');if(!target || isBusy()) return;
    if(target.hasAttribute('data-request-ai-fix')){
      const instruction=$('rubric-fix-instruction')?.value.trim();if(!instruction){window.showToast('Describe the change you want first.','info');$('rubric-fix-instruction')?.focus();return;}
      fixInstruction=instruction;const criteria=draftIssue?clone(draftIssue.criteria):null;
      await generateSuggestion($('author-ai-form'),{instruction,criteria,mode:$('rubric-fix-mode')?.value||'replace'});return;
    }
    if(target.hasAttribute('data-load-rejected-criteria')){
      if(!draftIssue)return;
      const issue=clone(draftIssue);let createdCopy=false;
      if(!editable()){
        if(!await MisraWorkspace.confirm('Create an editable correction draft and load the rejected proposal for correction? Your approved version remains in history.'))return;
        await action(async current=>{const saved=await MisraAPI.createRubricVersion(question.id,{rubric:clone(rubric),source:'manual',apply_instructor_preferences:false,change_summary:'Correction draft for reviewing an AI mark-total discrepancy.'});if(current!==epoch)return;version=saved;versions.unshift(saved);rubric=normalize(saved.rubric_json,question.max_score);});
        if(!editable())return;createdCopy=true;
      }
      if(!createdCopy&&(!pendingImport()||issue.max_score!==rubric.max_score)&&!await MisraWorkspace.confirm('Load the rejected criteria into this unsaved editor for correction'+(issue.max_score!==rubric.max_score?' and use the requested '+issue.max_score+'-mark draft total':'')+'? Saved versions stay unchanged.'))return;
      sync();rubric.max_score=issue.max_score;$('author-max').value=String(issue.max_score);rubric.criteria=normalize({criteria:issue.criteria},rubric.max_score).criteria;manualCriteria=true;dirty=true;suggestion=null;draftIssue=null;assistError='The rejected criteria are loaded for correction. Adjust the allocations until the total matches; nothing has been saved.';render();
      const details=$('rubric-workspace').querySelector('.manual-rubric-details');if(details)details.open=true;$('author-total')?.scrollIntoView({block:'center'});return;
    }
    if(target.hasAttribute('data-quick-check-total')){$('author-max').scrollIntoView({block:'center'});$('author-max').focus();return;}
    if(target.hasAttribute('data-quick-check-answer')){$('author-key-section').open=true;$('author-key-section').scrollIntoView({block:'center'});return;}
    if(target.hasAttribute('data-quick-save-review')){await save(false);if(!dirty&&!uncertain)await window.MisraAssessmentGuide.show('review');return;}
    if(target.hasAttribute('data-quick-save')){
      sync();const name=$('quick-preset-name').value.trim();
      if(!name){$('quick-helper-status').textContent='Give this preset a name first.';$('quick-preset-name').closest('details').open=true;$('quick-preset-name').focus();return;}
      const rounding=rubric.policy.rounding_tolerance_percent;
      if(rounding!=null&&(!Number.isFinite(rounding)||rounding<0||rounding>100)){$('quick-helper-status').textContent='Enter a rounding tolerance between 0 and 100, or leave it blank.';return;}
      const items=readPresets(),existing=items.find(p=>p.name.toLowerCase()===name.toLowerCase());
      if(existing&&!await MisraWorkspace.confirm('Replace the saved preset “'+name+'”? Existing questions will keep their current rules.'))return;
      if(!existing&&items.length>=20){$('quick-helper-status').textContent='You have 20 presets for this course. Delete one before adding another.';return;}
      const entry={name,policy:Object.fromEntries([...Object.keys(quickChoices),'rounding_tolerance_percent'].map(k=>[k,rubric.policy[k]]))};
      try{localStorage.setItem(presetKey(),JSON.stringify([...items.filter(p=>p!==existing),entry]));render();$('quick-helper-status').textContent='Preset saved in this browser. It is ready for the next question in this course.';}catch(_){$('quick-helper-status').textContent='Browser storage is unavailable. Your question edits are still here.';}return;
    }
    if(target.hasAttribute('data-quick-load')||target.hasAttribute('data-quick-delete')){
      const selected=$('quick-preset').value,items=readPresets(),preset=selected===''?null:items[Number(selected)];
      if(!preset){$('quick-helper-status').textContent='Choose a saved preset first.';return;}
      if(target.hasAttribute('data-quick-delete')){
        if(!await MisraWorkspace.confirm('Delete preset “'+preset.name+'” from this browser? Existing questions are unchanged.'))return;
        try{localStorage.setItem(presetKey(),JSON.stringify(items.filter(p=>p!==preset)));render();$('quick-helper-status').textContent='Preset deleted.';}catch(_){$('quick-helper-status').textContent='Could not update browser storage.';}return;
      }
      sync();applyQuickPolicy(preset.policy);render();$('quick-helper-status').textContent='Preset applied to this draft. Review the rules before generating or approving.';return;
    }
    if(target.hasAttribute('data-quick-ai')){
      const rounding=$('quick-rounding');if(!rounding.checkValidity()){rounding.closest('details').open=true;rounding.reportValidity();return;}
      if(!question?.id){
        sync();const maximum=hundredths(rubric.max_score);
        if(!$('author-number').value.trim()||!$('author-question-text').value.trim()||!Number.isFinite(maximum)||maximum<=0||maximum>999999){$('quick-helper-status').textContent='Enter the question number, wording and total marks first.';return;}
        await action(async current=>{
          const body={approve_initial_rubric:false,scoring_contract:'needs_exact_scoring',question_number:$('author-number').value.trim(),question_text:$('author-question-text').value.trim(),max_score:rubric.max_score,language:$('author-language').value,grading_approach:rubric.policy.grading_approach,policy:clone(rubric.policy),criteria:[{title:'Awaiting scoring draft',description:'Placeholder only. Generate or write scoring criteria, then review and approve the whole guide before grading.',points:rubric.max_score,partial_credit_allowed:true}]};
          let result;
          try{result=await MisraAPI.createQuestion(exam.id,body);if(!result?.id&&!result?.question?.id)throw Error('Question creation could not be confirmed.');}catch(e){if(!e.status||e.status>=500)uncertain=true;throw e;}
          if(current!==epoch)return;dirty=false;loaded=false;busy=false;await load(result.question?.id||result.id);
          $('author-key-section').open=true;$('author-key-section').scrollIntoView({block:'center'});
          if($('quick-helper-status'))$('quick-helper-status').textContent='Question saved as an unfinished draft. Add the reference answer below, then choose Generate AI draft. It cannot be approved until real scoring criteria are ready.';
          window.dispatchEvent(new CustomEvent('misra:ledger-foundations-changed'));
        });return;
      }
      $('author-ai-form')?.requestSubmit();return;
    }
    if(target.hasAttribute('data-quick-manual')){
      sync();manualCriteria=true;render();const manual=$('rubric-workspace').querySelector('.manual-rubric-details');if(manual)manual.open=true;$('ac-0-title')?.focus();$('author-criteria-title')?.scrollIntoView({block:'center'});return;
    }
    if(target.dataset.builderQuestion){await choose(target.dataset.builderQuestion);return;}
    if(target.hasAttribute('data-manual-criteria')){
      sync();manualCriteria=true;render();const details=$('rubric-workspace').querySelector('.manual-rubric-details');if(details)details.open=true;$('ac-0-title')?.focus();return;
    }
    if(target.dataset.acceptHint){const input=$(target.dataset.acceptHint);if(acceptHint(input.id))input.focus();return;}
    if(target.hasAttribute('data-dismiss-proposal')){sync();suggestion=null;draftIssue=null;dismissedHints.clear();render();($('rubric-workspace').querySelector('[data-quick-ai]')||$('author-ai-form')?.querySelector('button'))?.focus();return;}
    if(target.hasAttribute('data-apply-rubric')){await useSuggestion();return;}
    if(target.hasAttribute('data-apply-criterion')){await useSuggestion(Number(target.dataset.applyCriterion));return;}
    if(target.hasAttribute('data-author-delete')){await removeQuestion();return;}
    if(target.hasAttribute('data-author-survey-later')){sessionStorage.setItem(reminderKey(),'1');target.closest('.survey-reminder').remove();}
    if(target.hasAttribute('data-author-survey')){
      const untouchedNew=!question?.id&&blankDraft===JSON.stringify({question,rubric})&&!MisraAnswerKeys.hasUnsaved()&&!MisraMaterials.hasUnsaved();
      if(untouchedNew)dirty=false;
      if(untouchedNew||await saveEdits())location.assign(`marking-survey.html?return_exam_id=${encodeURIComponent(exam.id)}`);
    }
    if(target.hasAttribute('data-author-approve')) save(true);
    if(target.hasAttribute('data-author-add')) {
      sync();rubric.criteria.push(normalize({criteria:[{title:'',description:'',points:1,scoring_type:'binary',partial_credit_allowed:false}]},1).criteria[0]);dirty=true;render();$(`ac-${rubric.criteria.length-1}-title`).focus();
    }
    if(target.hasAttribute('data-author-remove')) {
      sync();const index=Number(target.dataset.authorRemove);rubric.criteria.splice(index,1);dirty=true;render();
      ($( `ac-${Math.min(index,rubric.criteria.length-1)}-title`)||$('rubric-workspace').querySelector('[data-author-add]')).focus();
    }
    if(target.dataset.detailAdd||target.dataset.detailRemove){
      const row=target.closest('[data-author-criterion],[data-credit-row]'),i=Number(row.dataset.authorCriterion??row.dataset.creditRow);
      sync();const c=rubric.criteria[i],key=target.dataset.detailAdd||target.dataset.detailRemove;
      if(target.dataset.detailAdd)c[key].push(key==='performance_levels'?{label:'',description:'',points_earned:NaN}:{description:'',guidance:''});
      else c[key].splice(Number(target.dataset.detailIndex),1);
      dirty=true;render();
      const panel=$('rubric-workspace').querySelector(key==='performance_levels'?`[data-credit-row="${i}"] .rubric-levels`:`[data-author-criterion="${i}"] .author-credit-details`);
      panel.open=true;
      if(target.dataset.detailAdd)(key==='performance_levels'?$(`al-${i}-${c[key].length-1}-points`):$(`ae-${i}-${c[key].length-1}-description`)).focus();
      else panel.querySelector('summary').focus();
    }
    if(target.dataset.authorVersion) {if(!await canLeave()) return;const selected=versions.find(v=>v.id===target.dataset.authorVersion);if(selected) {suggestion=null;draftIssue=null;manualCriteria=false;dismissedHints.clear();version=selected;rubric=normalize(selected.rubric_json,question.max_score);dirty=false;failure=notice='';render();}}
    if(target.hasAttribute('data-author-profile') && await MisraWorkspace.confirm('Replace this draft’s preference fields with your approved profile? Nothing is saved until you save or approve.')) {sync();for(const key of ['method_credit','alternative_methods_allowed','handwritten_syntax_policy','notation_policy','error_carried_forward','language_quality_policy','arithmetic_error_policy','units_policy','rounding_tolerance_percent','evidence_requirement','illegible_response_policy']) {const value=profile?.derived_proposal?.[key];if(value!=null) rubric.policy[key]=value;}const guidance=profile?.derived_proposal?.custom_instructions;if(guidance&&!rubric.policy.custom_instructions?.includes(guidance))rubric.policy.custom_instructions=[rubric.policy.custom_instructions,guidance].filter(Boolean).join('\n');dirty=true;render();}
    if(target.hasAttribute('data-author-mode')) {const selected=$('author-mode').value;action(async current=>{await MisraAPI.updateGradingPolicy(question.id,{mode:selected});if(current!==epoch) return;mode=selected;notice='Grading input saved separately for future jobs.';});}
  });
  function acceptHint(id){
    const input=$(id);
    if(!input||input.disabled||input.value.trim()||!suggestion)return false;
    const index=Number(input.closest('[data-author-criterion]').dataset.authorCriterion);
    const value=suggestionFor(rubric.criteria[index])?.[input.dataset.criterionField];
    if(!value)return false;
    input.value=value;input.dispatchEvent(new Event('input',{bubbles:true}));
    $('author-assist-status').textContent='Suggestion inserted in this draft.';
    return true;
  }
  $('rubric-workspace').addEventListener('keydown',e=>{
    const forwardTab=e.key==='Tab'&&!e.shiftKey&&!e.ctrlKey&&!e.altKey&&!e.metaKey&&!e.isComposing;
    if(forwardTab&&e.target.matches('[data-apply-rubric]')&&suggestion&&pendingImport()&&!isBusy()){
      e.preventDefault();
      useSuggestion();
      return;
    }
    const hint=e.target.parentElement?.nextElementSibling;
    if(!hint?.matches('[data-hint-for]')||hint.dataset.hintFor!==e.target.id)return;
    if(forwardTab&&acceptHint(e.target.id))e.preventDefault();
    if(e.key==='Escape'){dismissedHints.add(e.target.id);hint.remove();}
  });
  function validSuggestion(result,id,max){
    const value=result?.rubric;
    return result?.question_id===id&&value?.scoring_contract==='exact'&&value.max_score===max&&
      Array.isArray(value.criteria)&&value.criteria.length>0&&value.criteria.length<=32&&
      value.criteria.every(c=>typeof c.id==='string'&&typeof c.title==='string'&&typeof c.description==='string'&&
        Number.isFinite(c.points)&&['binary','scaled'].includes(c.scoring_type)&&Array.isArray(c.performance_levels));
  }
  function requestedRepairTotal(instruction){
    if(!instruction)return null;
    const text=String(instruction).replace(/&#(x[0-9a-f]+|[0-9]+);/gi,(whole,code)=>{const value=code[0].toLowerCase()==='x'?parseInt(code.slice(1),16):Number(code);return value>0&&value<=0x10ffff?String.fromCodePoint(value):whole;}).replaceAll('**','').replace(/&nbsp;/gi,' ');
    const heading=[...text.matchAll(/\bQuestion\s+[\w.]+\s*:?[^\n]*?\(\s*(\d+(?:\.\d+)?)\s*(?:pts?|points?|marks?)\b/gi)].find(match=>! /\b(?:marking|rubric)\s*\(/i.test(match[0]));
    const parts=[...text.matchAll(/\b(?:marking|rubric)\s*\(\s*(\d+(?:\.\d+)?)\s*(?:pts?|points?|marks?)\s*\)/gi)];
    if(!heading&&!parts.length)return null;
    return {maximum:heading?Number(heading[1]):parts.reduce((sum,part)=>sum+Number(part[1]),0),parts:parts.length};
  }
  async function generateSuggestion(form,fixRequest=null){
    if(isBusy()||loading||!question?.id)return;
    const statedTotal=requestedRepairTotal(fixRequest?.instruction);
    const requestedMaximum=statedTotal?statedTotal.maximum:Number($('author-max').value);
    if(!Number.isFinite(requestedMaximum)||requestedMaximum<=0||requestedMaximum>9999.99||!Number.isFinite(hundredths(requestedMaximum))){window.showToast('Use a positive requested total with at most two decimal places.','error');return;}
    if(statedTotal&&requestedMaximum!==Number($('author-max').value)){
      if(!await MisraWorkspace.confirm('Your instructions specify '+requestedMaximum+' marks, while this question currently has '+$('author-max').value+'. Prepare a replacement proposal for '+requestedMaximum+' marks? The saved question is unchanged until you accept and save. Check whether your instructions cover only one question part.',{title:'Use the requested marking total?',action:'Prepare '+requestedMaximum+'-mark proposal'}))return;
    }else if(!fixRequest&&!pendingImport()&&rubric.criteria.length&&!await MisraWorkspace.confirm('Generate a new AI proposal? Your current criteria stay unchanged unless you explicitly accept a replacement.',{title:'Prepare another proposal?',action:'Generate proposal'}))return;
    assistError='';draftIssue=null;
    aiFields=Object.fromEntries([...new FormData(form)].filter(([,v])=>String(v).trim()));
    const id=question.id,selectedVersion=version?.id;
    const replacement=Boolean(fixRequest?.instruction&&(fixRequest.mode||'replace')==='replace');
    const keyIssue=replacement?null:MisraAnswerKeys.draftingIssue();
    const keySaved=replacement||(!keyIssue&&await MisraAnswerKeys.saveDraft());
    if(question?.id!==id||version?.id!==selectedVersion||isBusy())return;
    if(!keySaved){
      invalidateSuggestion();
      assistError=keyIssue||MisraAnswerKeys.draftingIssue()||'Save a valid answer key before generating the draft.';
      const status=$('author-assist-status');
      status.textContent=assistError;
      status.classList.add('form-error');if($('quick-helper-status'))$('quick-helper-status').textContent=assistError;
      $('author-key-section').open=true;
      return;
    }
    sync();
    const revision=contextRevision,max=rubric.max_score,text=$('author-question-text').value.trim();
    if(!text||!(hundredths(max)>0)||max>9999.99){
      window.showToast('Enter the question text and its total marks before generating.','error');return;
    }
    const body={...aiFields,...(fixRequest?.instruction?{repair_instructions:fixRequest.instruction,repair_mode:fixRequest.mode||'replace'}:{}),grading_approach:rubric.policy.grading_approach,policy:clone(rubric.policy),
      preview_question:{text,max_score:requestedMaximum,language:$('author-language').value},
      ...(replacement?{}:{preview_answer_key:MisraAnswerKeys.draftingSelection()}),
      criterion_cues:(replacement?[]:(fixRequest?.criteria||rubric.criteria)).slice(0,24).map(c=>({id:c.id,title:c.title,description:c.description.slice(0,800),...(Number.isFinite(c.points)&&c.points>0?{points:c.points}:{})}))};
    let keyChanged=false;
    await action(async current=>{
      suggestion=null;draftIssue=null;dismissedHints.clear();
      suggesting=true;render();
      try{
        const result=await MisraAPI.previewRubric(id,body);
        if(current!==epoch||question?.id!==id||version?.id!==selectedVersion)return;
        if(revision!==contextRevision)throw Error('The question or answer key changed while drafting. Generate a fresh suggestion.');
        if(!validSuggestion(result,id,requestedMaximum))throw Error('Could not use this suggestion with the current question total. Save any changed marks, then try again.');
        suggestion=normalize(result.rubric,requestedMaximum);suggestionBaseMaximum=max;dismissedHints.clear();
      }catch(error){
        if(current===epoch){
          assistError=error.message;
          const issue=error.detail;if(issue?.code==='criterion_total_mismatch'&&Array.isArray(issue.criteria)&&issue.criteria.length<=32&&issue.criteria.every(c=>Number.isFinite(c.points)&&c.points>0)&&Number.isFinite(issue.max_score)&&Number.isFinite(issue.criterion_total)&&Number.isFinite(issue.difference))draftIssue=issue;
          keyChanged=error.detail?.code==='answer_key_changed';
        }
      }finally{if(current===epoch)suggesting=false;}
    });
    if(question?.id===id) {
      if(draftIssue){$('rubric-workspace').querySelector('.draft-total-issue')?.scrollIntoView({block:'center'});return;}
      if(keyChanged){
        $('author-key-section').open=true;
        MisraAnswerKeys.offerReload(()=>{
          if(question?.id!==id)return;
          assistError=MisraAnswerKeys.draftingIssue();
          render();
          ($('rubric-workspace').querySelector('[data-quick-ai]')||$('author-ai-form')?.querySelector('button'))?.focus();
        });
        return;
      }
      const target=$('rubric-workspace').querySelector('[data-apply-rubric]')||$('rubric-workspace').querySelector('[data-quick-ai]')||$('author-ai-form')?.querySelector('button');
      target?.focus();
      if(suggestion)$('rubric-workspace').querySelector('[data-apply-rubric]')?.scrollIntoView({block:'center',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'});
    }
  }
  async function useSuggestion(index=null){
    if(!suggestion||!question?.id||isBusy()||loading)return;
    sync();
    const proposal=suggestion,id=question.id, selectedVersion=version?.id;
    if(suggestionBaseMaximum!==null&&suggestionBaseMaximum!==rubric.max_score){window.showToast('The question total changed after this proposal. Generate a new suggestion.','error');return;}
    const changesMaximum=proposal.max_score!==rubric.max_score;
    if(index!==null&&changesMaximum){window.showToast('Use all suggested criteria to apply the requested new total together.','info');return;}
    const placeholder=pendingImport();
    if(index===null&&(changesMaximum||rubric.criteria.length&&!placeholder)&&
        !await MisraWorkspace.confirm(changesMaximum?'Replace the criteria and change the draft total from '+rubric.max_score+' to '+proposal.max_score+' marks? Review the question wording before approving.':'Replace the criteria for this question with the AI draft? Your answer key and question details stay in place.'))return;
    if(suggestion!==proposal||question?.id!==id||version?.id!==selectedVersion||isBusy())return;
    if(!editable()){
      await action(async current=>{
        const draft={...rubric,max_score:proposal.max_score,criteria:clone(proposal.criteria),scoring_contract:'exact'};
        const saved=await MisraAPI.createRubricVersion(id,{rubric:draft,source:'ai',change_summary:'AI draft accepted in Rubric Builder.'});
        if(current!==epoch)return;
        version=saved;versions.unshift(saved);rubric=normalize(saved.rubric_json,question.max_score);suggestion=null;draftIssue=null;
        notice='AI draft saved. Review it before approving.';
      });
      if(!suggestion)window.dispatchEvent(new CustomEvent('misra:ledger-foundations-changed'));
      const details=$('rubric-workspace').querySelector('.manual-rubric-details');if(details)details.open=true;
      $('author-criteria-title')?.focus();
      return;
    }
    if(changesMaximum){rubric.max_score=proposal.max_score;$('author-max').value=String(proposal.max_score);}
    if(placeholder)rubric.criteria=[];
    manualCriteria=true;
    if(index===null){rubric.criteria=clone(proposal.criteria);suggestion=null;draftIssue=null;}
    else{
      const row=proposal.criteria[index];
      const match=rubric.criteria.findIndex(c=>c.id===row.id);
      if(match<0)rubric.criteria.push(clone(row));
      else rubric.criteria[match]={...rubric.criteria[match],...clone(row)};
    }
    dirty=true;failure='';render();if($('quick-helper-status'))$('quick-helper-status').textContent='Suggested criteria applied to this draft. Save and review the guide to continue.';
    const criteriaDetails=$('rubric-workspace').querySelector('.manual-rubric-details');if(criteriaDetails)criteriaDetails.open=true;
    $('author-criteria-title')?.focus();
  }
  $('rubric-workspace').addEventListener('submit',e=>{
    if(e.target.id!=='author-ai-form')return;
    e.preventDefault();generateSuggestion(e.target);
  });
  async function saveEdits(){
    if(isBusy() || uncertain)return false;
    if(dirty)await save(false);
    if(dirty || uncertain)return false;
    if(!await MisraAnswerKeys.saveDraft())return false;
    if(!await MisraMaterials.saveDraft())return false;
    return !hasUnsaved();
  }
  window.MisraLedgerEditors={async previewFix(issue=null){if(issue?.code==='criterion_total_mismatch'&&Array.isArray(issue.criteria)){draftIssue=issue;assistError=issue.message||'Review the proposed marks below.';render();$('rubric-workspace').querySelector('.draft-total-issue')?.scrollIntoView({block:'center'});return;}if($('author-ai-form')){assistError='Check the question total and saved answer below. The AI will propose corrected criteria for your review.';$('quick-helper-status').textContent=assistError;$('author-ai-form').requestSubmit();}},reset,show,hasUnsaved,canLeave,isBusy,saveEdits,hide(){ $('native-authoring').hidden=true;$('native-library').hidden=true; }};
})();
