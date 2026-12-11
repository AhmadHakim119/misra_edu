const {staticWorkspace}=require('./fixtures/static-workspace');
const {answerWorkspaceDialog}=require('./fixtures/workspace-dialog');
const {test,expect}=require('@playwright/test');
async function fixture(page,{failSave=false,failApprove=false,holdSave=false,holdQuestion=false,failCreate=false,withSources=false,multipleCriteria=false,expandedProfile=null,automaticPreferences=true,initialDraft=false,failDelete=false,holdDelete=false,questionRows=null,holdKey=false,dropDefinition=false,setupRoute=false,pendingRubric=false}={}) {
  await staticWorkspace(page);
  const writes=[];let releaseSave,releaseQuestion,releaseDelete,releaseKey;
  const saveGate=new Promise(r=>releaseSave=r),questionGate=new Promise(r=>releaseQuestion=r),deleteGate=new Promise(r=>releaseDelete=r),keyGate=new Promise(r=>releaseKey=r);
  const base={schema_version:2,max_score:2,criteria:[{id:'work',title:'Work calculation',description:'Use W = Fd with units',points:2,scoring_type:'scaled',partial_credit_allowed:false,performance_levels:[{label:'Correct',description:'Correct result and units',points_earned:2}],common_errors:[{description:'Arithmetic error',guidance:'Follow method-credit policy'}],alternative_methods:['Equivalent rearrangement'],required_evidence:['Formula','Result']}],policy:{grading_approach:'strict',units_policy:'required',method_credit:'partial',arithmetic_error_policy:'criterion_specific',rounding_tolerance_percent:1,alternative_methods_allowed:false}};
  let qs=[{id:'q',question_number:'1',question_text:'Calculate work for 82 N acting through 3 m.',max_score:2}],vs=[{id:'r',version_number:1,status:'approved',rubric_json:base}],keys=[],materials=[];
  if(questionRows)qs=questionRows;
  if(initialDraft)vs[0].status='draft';
  if(pendingRubric)base.scoring_contract='needs_exact_scoring';
  if(multipleCriteria) {
    base.criteria[0].points=1;base.criteria[0].performance_levels[0].points_earned=1;
    base.criteria.push({id:'units',title:'الوحدة الصحيحة — Correct units',description:'State the result in joules.',points:1,scoring_type:'binary',partial_credit_allowed:false,required_evidence:['Joules'],performance_levels:[],common_errors:[],alternative_methods:[]});
  }
  if(withSources){base.reference_context='Retained teaching reference: work is force times displacement.';base.acceptable_answers=['Equivalent force-distance product'];base.notes='Synthetic instructor note: retain the units rule.';}
  if(withSources){qs.push({id:'q-other',question_number:'2',question_text:'Explain why equal force-distance products do equal work.',max_score:2});vs[0].status='draft';keys=[{id:'k',version_number:1,status:'draft',mode:'reference',reference_text:'W = Fd = 246 J.',acceptable_answers:[],document_refs:[]}];materials=[{id:'m',title:'Synthetic chapter: work and energy',versions:[{id:'v',version_number:1,status:'approved',ingestion_status:'ready',page_count:1,approved_page_indices:[0]}]}];}
  await page.route('**/api/**',async route=>{
    const req=route.request(),p=new URL(req.url()).pathname.replace('/api',''),method=req.method();let body={};
    if(p==='/auth/me') body={id:'u',role:'teacher'};
    else if(p==='/auth/settings')body={use_marking_preferences:automaticPreferences,has_approved_profile:Boolean(expandedProfile),survey_completed:Boolean(expandedProfile)};
    else if(p==='/exams') body=[{id:'e',course_id:'c',title:'Synthetic physics pilot',course_code:'TEST'},{id:'e2',course_id:'c2',title:'Other assessment'}];
    else if(p==='/submissions') body=[];
    else if(p==='/jobs') body={items:[]};
    else if(p==='/instructor-preference-versions') body=expandedProfile?[expandedProfile]:[];
    else if(p.endsWith('/setup-readiness')) body={ready:true,questions:[{question_id:'q',question_number:'1',max_score:2,approved:true,rubric_version:1}],message:'Approved definitions checked.'};
    else if(p.endsWith('/marking-guide'))body={exam_id:p.split('/')[2],review_token:'a'.repeat(64),can_approve:true,pending_count:vs[0].status==='draft'||keys[0]?.status==='draft' ? 1 : 0,total_marks:qs.length*2,errors:[],warnings:[],questions:(p.includes('/e2/') ? [{id:'q2',question_number:'2',question_text:'Other wording',max_score:2}] : qs).map(q=>({question_id:q.id,question_number:q.question_number,question_text:q.question_text,max_score:2,grading_input:'image_text_required',rubric_status:vs[0].status,rubric:vs[0].rubric_json,answer_key:keys[0] || {mode:'no_fixed_answer'},sources:withSources?{mode:'required',bindings:[{version_id:'v',page_indices:[0]}]}:null,source_exception:null,source_references:withSources?[{title:'Synthetic chapter: work and energy',version_id:'v',version_number:1,page_indices:[0]}]:[],errors:[],warnings:[]}))};
    else if(p.endsWith('/marking-guide/approve')){writes.push({kind:'approve'});if(failApprove)return route.fulfill({status:503,json:{detail:'Synthetic approval outage'}});vs[0].status='approved';if(keys[0])keys[0].status='approved';body={exam_id:'e',approved_version_ids:['d'],message:'Assessment guide approved.'};}
    else if(p.startsWith('/exams/') && p.endsWith('/material-scopes')) body={versions:withSources?[{id:'ds',version_number:1,status:'draft',mode:'required',bindings:[{version_id:'v',page_indices:[0]}]}]:[],questions:[]};
    else if(p.endsWith('/questions')) {
      if(method==='GET') {if(holdQuestion && p.includes('/e/')) await questionGate;body=p.includes('/e2/') ? [{id:'q2',question_number:'2',question_text:'Other wording',max_score:2}] : qs;}
      else {writes.push({kind:'question',body:req.postDataJSON()});if(failCreate) return route.fulfill({status:503,json:{detail:'Synthetic interrupted creation'}});const q={id:'new',question_number:'2',question_text:req.postDataJSON().question_text,max_score:2};qs.push(q);vs=[{id:'new-r',version_number:1,status:'draft',rubric_json:{...base,criteria:req.postDataJSON().criteria}}];body=q;}
    } else if(method==='DELETE'&&/^\/questions\/[^/]+$/.test(p)){
      writes.push({kind:'delete',id:p.split('/')[2]});if(holdDelete)await deleteGate;
      if(failDelete)return route.fulfill({status:failDelete==='uncertain'?503:409,json:{detail:failDelete==='uncertain'?'Synthetic deletion interruption':'Papers already exist for this assessment. This question cannot be deleted.'}});
      qs=qs.filter(q=>q.id!==p.split('/')[2]);return route.fulfill({status:204});
    } else if(p.endsWith('/rubric')) body={rubric:base,rubric_version_id:'r'};
    else if(p.endsWith('/rubric-versions')) {
      if(method==='GET') body=vs;
      else {writes.push({kind:'draft',body:req.postDataJSON()});const rubric=structuredClone(req.postDataJSON().rubric);if(req.postDataJSON().apply_instructor_preferences&&automaticPreferences&&expandedProfile)Object.assign(rubric.policy,expandedProfile.derived_proposal);body={id:'d',version_number:2,status:'draft',rubric_json:rubric};vs=[body,...vs];}
    } else if(p.startsWith('/rubric-versions/')) {
      if(holdSave && method==='PUT') await saveGate;
      if(p.endsWith('/approve')) {writes.push({kind:'approve'});if(failApprove) return route.fulfill({status:503,json:{detail:'Synthetic approval outage'}});vs[0].status='approved';body={message:'Approved'};}
      else {writes.push({kind:'save',body:req.postDataJSON()});if(failSave) return route.fulfill({status:422,json:{detail:'Synthetic validation rejection'}});vs[0].rubric_json=req.postDataJSON().rubric;if(dropDefinition)delete vs[0].rubric_json.question_definition;body=vs[0];}
    } else if(p.endsWith('/rubric-preview')) {
      writes.push({kind:'suggest',body:req.postDataJSON()});
      const proposed={...base,scoring_contract:'exact',criteria:base.criteria.map(c=>({...c,
        scoring_type:'binary',partial_credit_allowed:false,description:'Shows the force-distance product.'}))};
      body={question_id:p.split('/')[2],rubric:proposed};
    }
    else if(p.endsWith('/grading-policy')) {if(method==='PUT') writes.push({kind:'routing',body:req.postDataJSON()});body={mode:'adaptive'};}
    else if(p.includes('/answer-key-versions')) {
      if(method==='GET') {if(holdKey)await keyGate;body=keys;}
      else if(p.endsWith('/approve')) {writes.push({kind:'key-approve'});keys[0].status='approved';body=keys[0];}
      else {writes.push({kind:'key-save',body:req.postDataJSON()});body={id:'k',version_number:1,status:'draft',...req.postDataJSON()};keys=[body];}
    } else if(p.endsWith('/materials/text')) {writes.push({kind:'material',body:req.postDataJSON()});body={id:'m',title:req.postDataJSON().title,versions:[{id:'v',version_number:1,status:'draft',ingestion_status:'ready',media_type:'text/plain',page_count:1,approved_page_indices:[]}]};materials=[body];}
    else if(p.endsWith('/materials')) body=materials;
    else if(p.includes('/materials/') && p.endsWith('/pages')) body={version:materials[0].versions[0],items:[{page_index:0,text:'W = Fd.',text_sha256:'a'.repeat(64),chunks:[]}]};
    else if(p.includes('/materials/') && method==='PUT') {writes.push({kind:'page',body:req.postDataJSON()});body={};}
    else if(p.includes('/materials/') && p.endsWith('/approve')) {writes.push({kind:'material-approve',body:req.postDataJSON()});materials[0].versions[0].status='approved';materials[0].versions[0].approved_page_indices=[0];body=materials[0].versions[0];}
    else if(p.endsWith('/material-scopes')) body=[];
    else if(p.endsWith('/effective-material-scope')) body={origin:'none'};
    await route.fulfill({json:body});
  });
  await page.goto(`/app/${setupRoute?'setup':'index'}.html?exam_id=e`);
  await expect(page.locator('#exam-title')).toHaveText('Synthetic physics pilot');
  if(setupRoute) {
    await page.getByRole('button',{name:'Continue with saved questions',exact:true}).click();
    await expect(page.locator('#guide-outline')).toBeVisible();
  }
  else await page.locator('#sources-link').click();
  return {writes,releaseSave,releaseQuestion,releaseDelete,releaseKey};
}
async function questionDeleteAction(page) {
  const action=page.locator('[data-author-delete]');
  if(!await action.isVisible())await page.locator('[data-author-section=options]>summary').click();
  return action;
}

async function openCriteria(page) {
  const criteria=page.locator('.manual-rubric-details');
  const summary=criteria.locator(':scope > summary');
  await expect(summary).toBeVisible();
  if(await criteria.getAttribute('open')===null) await summary.click();
  return criteria;
}
async function reviewGuide(page) {
  const focusedReview=page.getByRole('button',{name:'Review whole guide',exact:true});
  const review=await focusedReview.isVisible() ? focusedReview : page.locator('#guide-review-tab');
  await review.click();
}
async function generateRubric(page) {
  const regeneration=page.locator('details.teacher-regeneration');
  if(await regeneration.isVisible()) {
    if(await regeneration.getAttribute('open')===null) await regeneration.locator(':scope > summary').click();
    await regeneration.getByRole('button',{name:'Generate replacement proposal',exact:true}).click();
    await answerWorkspaceDialog(page,'confirm');
  } else {
    await page.locator('.teacher-helper [data-quick-ai]').click();
  }
}
async function edit(page) {
  await page.locator('#author-rubrics').click();
  await page.locator('[data-guide-question="q"]').first().click();
  await expect(page.locator('#ac-0-title')).toHaveValue('Work calculation');
  await page.getByRole('button',{name:'Create editable draft',exact:true}).click();
  await expect(page.getByRole('button',{name:'Save draft',exact:true})).toBeVisible();
  await openCriteria(page);
}

test('saved question definition correction stays a draft and preserves the original definition',async({page},info)=>{
  const state=await fixture(page);await edit(page);
  await expect(page.locator('#author-question-text')).toBeEditable();await expect(page.locator('#author-number')).toBeEditable();
  await page.locator('#author-number').fill('p6.1');await page.locator('#author-question-text').fill('Corrected printed question, without repeated wording.');
  await page.getByRole('button',{name:'Save draft',exact:true}).click();
  const saved=state.writes.find(w=>w.kind==='save').body.rubric.question_definition;
  expect(saved).toEqual({question_number:'p6.1',question_text:'Corrected printed question, without repeated wording.',language:'en',previous:{question_number:'1',question_text:'Calculate work for 82 N acting through 3 m.',language:'en'}});
  await page.reload();await page.locator('#sources-link').click();await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();
  await expect(page.locator('#author-number')).toHaveValue('p6.1');await expect(page.locator('#author-question-text')).toHaveValue(saved.question_text);
  expect(state.writes.filter(w=>w.kind==='approve')).toHaveLength(0);
  for(const theme of ['light','dark'])for(const language of ['en','ar']){
    await page.evaluate(({theme,language})=>{document.documentElement.dataset.theme=theme;localStorage.setItem('misra-language',language);MisraLocale.apply();},{theme,language});
    await page.screenshot({path:`.impeccable/review/question-corrections-20261026/after-${theme}-${language}-${info.project.name}.png`,fullPage:true,animations:'disabled'});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  }
});

test('failed question detail correction keeps number and wording edits',async({page})=>{
  await fixture(page,{failSave:true});await edit(page);await page.locator('#author-number').fill('p6.2');await page.locator('#author-question-text').fill('Retain this corrected question wording.');
  await page.getByRole('button',{name:'Save draft',exact:true}).click();await expect(page.locator('#author-error')).toContainText('Synthetic validation rejection');
  await expect(page.locator('#author-number')).toHaveValue('p6.2');await expect(page.locator('#author-question-text')).toHaveValue('Retain this corrected question wording.');
});

test('older API cannot silently discard question corrections and claim they were saved',async({page})=>{
  const state=await fixture(page,{dropDefinition:true});await edit(page);await page.locator('#author-number').fill('p6.1');await page.locator('#author-question-text').fill('Retain this question correction.');
  await page.getByRole('button',{name:'Save draft',exact:true}).click();await expect(page.locator('#author-error')).toContainText('Restart the API');
  await expect(page.locator('#author-number')).toHaveValue('p6.1');await expect(page.locator('#author-question-text')).toHaveValue('Retain this question correction.');
  await expect(page.locator('#author-state')).toContainText('Unsaved changes');expect(state.writes.filter(w=>w.kind==='approve')).toHaveLength(0);
});

test('guide identifiers and complete mixed-language wording have separate readable space',async({page},info)=>{
  const questionRows=[
    {id:'q',question_number:'MCQ 5.2',question_text:'Which statement is correct? Explain the choice using conservation of energy, describe the assumptions, and distinguish the kinetic energy of the object from the work done by the applied force. Include all relevant units in your explanation.',max_score:2},
    {id:'arabic',question_number:'سؤال 12.3',question_text:'احسب الشغل عندما تؤثر قوة مقدارها 82 N على جسم يتحرك مسافة 3 m. وضح طريقة الحل والافتراضات، واكتب النتيجة بوحدتها مع تفسير إشارة الشغل.',max_score:2},
    {id:'short',question_number:'1',question_text:'Find the work.',max_score:2},
  ];
  const state=await fixture(page,{questionRows});await page.locator('#author-rubrics').click();
  for(const direction of ['ltr','rtl'])for(const theme of ['light','dark']){
    await page.evaluate(({direction,theme})=>{document.documentElement.dir=direction;document.documentElement.dataset.theme=theme;},{direction,theme});
    await page.evaluate(()=>window.scrollTo(0,0));
    await page.screenshot({path:`.impeccable/review/usability-20261026/guide-${direction}-${theme}-${info.project.name}.png`,fullPage:true,animations:'disabled'});
    for(const [index,q]of questionRows.entries()){
      const row=page.locator('.guide-question-row').nth(index);
      await expect(row.locator('h4')).toHaveText(q.question_text);
      const bounds=await row.evaluate(el=>{const number=el.querySelector('.guide-question-number'),title=el.querySelector('h4');return{number:number.getBoundingClientRect().toJSON(),title:title.getBoundingClientRect().toJSON(),clipped:title.scrollHeight>title.clientHeight};});
      expect(bounds.number.bottom<=bounds.title.top||
        bounds.number.right<=bounds.title.left||bounds.title.right<=bounds.number.left).toBeTruthy();
      if(q.question_text.length>180){
        const fullQuestion=row.locator('.guide-full-question');
        await fullQuestion.locator('summary').press('Enter');
        await expect(fullQuestion.locator('p')).toBeVisible();
        await expect(fullQuestion.locator('p')).toHaveText(q.question_text);
        await fullQuestion.locator('summary').press('Enter');
        await expect(fullQuestion.locator('p')).toBeHidden();
      }else{
        expect(bounds.clipped).toBeFalsy();
        await expect(row.locator('.guide-full-question')).toHaveCount(0);
      }
      await expect(row.getByRole('button',{name:`Edit criteria for question ${q.question_number}`,exact:true})).toBeEnabled();
    }
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  }
  expect(state.writes).toHaveLength(0);
  await page.locator('#guide-outline [data-guide-question="q"]').focus();await page.keyboard.press('Enter');
  await expect(page.locator('#author-question-text')).toHaveValue(questionRows[0].question_text);
  await expect(page.getByRole('button',{name:'Create editable draft',exact:true})).toBeVisible();
});

test('opening a new untouched question can return to the guide without saving invalid content',async({page},info)=>{
  const state=await fixture(page,{initialDraft:true});await page.locator('#author-rubrics').click();await page.locator('#author-new-question').click();
  await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:`.impeccable/review/usability-20261026/new-question-initial-${info.project.name}.png`,fullPage:true,animations:'disabled'});
  await page.locator('#author-back').click();
  await expect(page.locator('#guide-outline')).toBeVisible();
  await expect(page.locator('#native-authoring')).toBeHidden();expect(state.writes).toHaveLength(0);
  await page.locator('#author-new-question').click();
  await expect(page.locator('#author-state')).toContainText('New question — not saved');
  for(const theme of ['light','dark']){
    if(await page.locator('html').getAttribute('data-theme')!==theme)await page.locator('#theme').click();
    await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:`.impeccable/review/usability-20261026/new-question-${theme}-${info.project.name}.png`,fullPage:true,animations:'disabled'});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  }
  await page.locator('#app-language').click();await expect(page.locator('#author-state')).toContainText('سؤال جديد');
  await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:`.impeccable/review/usability-20261026/new-question-rtl-dark-${info.project.name}.png`,fullPage:true,animations:'disabled'});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  await page.locator('#author-question-text').fill('Keep a real edit');await page.locator('#author-back').click();
  await expect(page.locator('#native-authoring')).toBeVisible();await expect(page.locator('#author-question-text')).toHaveValue('Keep a real edit');
  await expect(page.locator('#author-error')).toContainText('criterion');expect(state.writes).toHaveLength(0);
});

test('late guide loading cannot hide a new question or replace its real edits',async({page})=>{
  const state=await fixture(page,{initialDraft:true,holdKey:true});
  await page.evaluate(()=>{window.syntheticGuideLoad=MisraAssessmentGuide.show('questions');});
  await expect(page.locator('#ac-0-title')).toBeAttached();
  await page.locator('#author-new-question').click();
  await page.locator('#author-question-text').fill('Keep the newly opened question');
  state.releaseKey();await page.evaluate(()=>window.syntheticGuideLoad);
  await expect(page.locator('#native-authoring')).toBeVisible();
  await expect(page.locator('#author-question-text')).toHaveValue('Keep the newly opened question');
  await expect(page.locator('#author-state')).toContainText('Unsaved');expect(state.writes).toHaveLength(0);
});

test('existing question total can be corrected in its draft without deletion or approval',async({page},info)=>{
  const state=await fixture(page,{initialDraft:true});
  await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();
  await openCriteria(page);
  await page.locator('#rubric-workspace').screenshot({path:`.impeccable/review/draft-total-before-${info.project.name}.png`});
  await expect(page.locator('#author-max')).toHaveValue('2');
  await page.locator('#author-max').fill('4');
  await expect(page.locator('#author-total')).toHaveText('2 / 4 marks assigned · 2 under');
  await page.getByRole('button',{name:'Save draft',exact:true}).click();
  await expect(page.locator('#author-error')).toContainText('Criteria total 2, but this question is worth 4.');
  expect(state.writes.filter(w=>w.kind==='save')).toHaveLength(0);
  await page.locator('#ac-0-points').fill('4');
  await page.getByRole('button',{name:'Save draft',exact:true}).click();
  await expect(page.locator('#author-state')).toContainText('Draft saved');
  expect(state.writes.find(w=>w.kind==='save').body.rubric.max_score).toBe(4);
  expect(state.writes.some(w=>['approve','delete','question'].includes(w.kind))).toBeFalsy();
  for(const theme of ['light','dark']){
    await page.evaluate(value=>{document.documentElement.dataset.theme=value;},theme);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
    await page.locator('#rubric-workspace').screenshot({path:`.impeccable/review/draft-total-${theme}-${info.project.name}.png`});
  }
});
test('failed draft total save retains the corrected value and pending saves lock it',async({page})=>{
  const state=await fixture(page,{initialDraft:true,failSave:true,holdSave:true});
  await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();
  await openCriteria(page);
  await page.locator('#author-max').fill('4');await page.locator('#ac-0-points').fill('4');
  await page.getByRole('button',{name:'Save draft',exact:true}).click();
  await expect(page.locator('#author-max')).toBeDisabled();
  state.releaseSave();
  await expect(page.locator('#author-error')).toContainText('Synthetic validation rejection');
  await expect(page.locator('#author-max')).toHaveValue('4');
  await expect(page.locator('#author-max')).toBeEnabled();
  await expect(page.locator('#author-state')).toContainText('Unsaved');
});

test('delete question cancels without losing edits, then removes only the chosen draft',async({page})=>{
  const state=await fixture(page,{withSources:true});await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();
  await openCriteria(page);
  await page.locator('#ac-0-title').fill('Unsaved selected question edit');
  await (await questionDeleteAction(page)).click();await answerWorkspaceDialog(page,'cancel');
  await expect(page.locator('#ac-0-title')).toHaveValue('Unsaved selected question edit');expect(state.writes).toHaveLength(0);
  await (await questionDeleteAction(page)).click();await answerWorkspaceDialog(page,'confirm');
  await expect(page.locator('#guide-outline')).toBeVisible();await expect(page.locator('[data-guide-question="q"]')).toHaveCount(0);
  await expect(page.locator('#guide-outline [data-guide-question="q-other"]')).toBeVisible();await expect(page.locator('#guide-total')).toContainText('1 questions · 2 marks');
  expect(state.writes).toEqual([{kind:'delete',id:'q'}]);await expect(page.locator('#author-new-question')).toBeFocused();
  await page.reload();await page.locator('#sources-link').click();await page.locator('#author-rubrics').click();await expect(page.locator('[data-guide-question="q"]')).toHaveCount(0);
});

test('deleting the last draft question leaves an actionable empty guide',async({page})=>{
  const state=await fixture(page,{initialDraft:true});await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();
  await (await questionDeleteAction(page)).click();await answerWorkspaceDialog(page,'confirm');
  await expect(page.locator('#guide-outline')).toContainText('Add an exam question');await expect(page.locator('#guide-total')).toContainText('0 questions · 0 marks');
  expect(state.writes).toEqual([{kind:'delete',id:'q'}]);await expect(page.locator('#author-new-question')).toBeEnabled();
});

test('rejected deletion keeps the draft, unsaved criterion and original key text',async({page})=>{
  const state=await fixture(page,{withSources:true,failDelete:true});await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();
  await openCriteria(page);
  await page.locator('#ac-0-title').fill('Keep this unsaved criterion');await (await questionDeleteAction(page)).click();await answerWorkspaceDialog(page,'confirm');
  await expect(page.locator('#author-error')).toContainText('Papers already exist');await expect(page.locator('#ac-0-title')).toHaveValue('Keep this unsaved criterion');
  await expect(page.locator('#native-authoring')).toBeVisible();await expect(page.locator('#author-state')).toContainText('Unsaved');expect(state.writes).toEqual([{kind:'delete',id:'q'}]);
});

test('unconfirmed question deletion requires a reload before another write',async({page})=>{
  const state=await fixture(page,{initialDraft:true,failDelete:'uncertain'});await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();
  await (await questionDeleteAction(page)).click();await answerWorkspaceDialog(page,'confirm');
  await expect(page.locator('#author-error')).toContainText('Synthetic deletion interruption');await expect(page.locator('#author-state')).toContainText('Change not confirmed');
  await expect(page.locator('[data-author-delete]')).toBeDisabled();await expect(page.locator('#author-new-question')).toBeDisabled();await expect(page.locator('#author-reload')).toBeEnabled();
  expect(state.writes).toEqual([{kind:'delete',id:'q'}]);await page.locator('.editor-more-tools>summary').click();await page.locator('#author-reload').click();await expect(page.locator('[data-author-delete]')).toBeEnabled();
});

test('discard question removes an unsaved addition without an API write',async({page})=>{
  const state=await fixture(page);await edit(page);const before=state.writes.length;await page.locator('#author-new-question').click();await page.locator('#author-question-text').fill('Accidental unsaved question');
  await (await questionDeleteAction(page)).click();await answerWorkspaceDialog(page,'cancel');await expect(page.locator('#author-question-text')).toHaveValue('Accidental unsaved question');
  await (await questionDeleteAction(page)).click();await answerWorkspaceDialog(page,'confirm');await expect(page.locator('#guide-outline')).toBeVisible();
  expect(state.writes.length).toBe(before);await expect(page.locator('#guide-total')).toContainText('1 questions · 2 marks');
});

test('approved question history disables deletion and explains why',async({page})=>{
  await fixture(page);await edit(page);await expect(await questionDeleteAction(page)).toBeDisabled();
  await expect(page.locator('#question-delete-help')).toHaveText('Only unused draft questions can be deleted.');
});

test('pending question deletion locks duplicate actions and navigation',async({page})=>{
  const state=await fixture(page,{initialDraft:true,holdDelete:true});await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();
  await (await questionDeleteAction(page)).click();await answerWorkspaceDialog(page,'confirm');
  await expect(page.locator('[data-author-delete]')).toBeDisabled();await expect(page.locator('#author-new-question')).toBeDisabled();
  await page.locator('#author-back').click();await expect(page.locator('#native-authoring')).toBeVisible();expect(state.writes.filter(w=>w.kind==='delete')).toHaveLength(1);
  state.releaseDelete();await expect(page.locator('#guide-outline')).toBeVisible();
});

test('delete question action fits the question editor in both themes and Arabic',async({page},info)=>{
  await fixture(page,{initialDraft:true});await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();
  for(const variant of ['light','dark','rtl']){
    if(variant==='dark')await page.locator('#theme').click();if(variant==='rtl')await page.locator('#app-language').click();
    await expect(page.locator('[data-author-delete]')).toBeEnabled();expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
    await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:'.impeccable/review/question-delete-after-'+variant+'-'+info.project.name+'.png',fullPage:true,animations:'disabled'});
  }
});

test('expanded approved preferences apply to a rubric draft with explicit confirmation',async({page})=>{
  const state=await fixture(page,{expandedProfile:{id:'expanded',status:'approved',version_number:2,derived_proposal:{units_policy:'do_not_penalize',rounding_tolerance_percent:0,evidence_requirement:'complete_reasoning',illegible_response_policy:'manual_review',arithmetic_error_policy:'single_penalty',custom_instructions:'Flag contradictory answers for instructor review.'}}});
  await edit(page);await page.locator('[data-author-section=options]>summary').click();await page.getByRole('button',{name:'Use my approved profile',exact:true}).click();await answerWorkspaceDialog(page,'confirm');
  await page.getByRole('button',{name:'Save draft',exact:true}).click();
  const policy=state.writes.filter(w=>w.kind==='save').at(-1)?.body.rubric.policy;
  expect(policy).toMatchObject({units_policy:'do_not_penalize',rounding_tolerance_percent:0,evidence_requirement:'complete_reasoning',illegible_response_policy:'manual_review'});
  expect(policy.custom_instructions).toContain('Flag contradictory answers');expect(state.writes.some(w=>w.kind==='approve')).toBeFalsy();
});

test('new drafts automatically use survey rules while approved rules stay unchanged',async({page})=>{
  const state=await fixture(page,{expandedProfile:{id:'profile',status:'approved',derived_proposal:{units_policy:'do_not_penalize',rounding_tolerance_percent:0}}});
  await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();
  await expect(page.locator('#ap-units_policy')).toHaveValue('required');
  await page.getByRole('button',{name:'Create editable draft',exact:true}).click();
  await expect(page.locator('#ap-units_policy')).toHaveValue('do_not_penalize');await expect(page.locator('#ap-rounding')).toHaveValue('0');
  expect(state.writes.find(w=>w.kind==='draft').body.apply_instructor_preferences).toBeTruthy();expect(state.writes.some(w=>w.kind==='approve')).toBeFalsy();
  await page.locator('#author-new-question').click();await expect(page.locator('#ap-units_policy')).toHaveValue('do_not_penalize');
});

test('opting out keeps standard rules in newly created drafts',async({page})=>{
  await fixture(page,{expandedProfile:{id:'profile',status:'approved',derived_proposal:{units_policy:'do_not_penalize'}},automaticPreferences:false});
  await edit(page);await expect(page.locator('#ap-units_policy')).toHaveValue('required');
  await page.locator('#author-new-question').click();await expect(page.locator('#ap-units_policy')).toHaveValue('required_when_applicable');
});

test('optional survey reminder does not block rubric work and stays dismissed for the session',async({page},info)=>{
  const state=await fixture(page);await edit(page);
  await page.locator('[data-author-section=options]>summary').click();
  await expect(page.locator('.survey-reminder')).toContainText('Personalize your marking rules · Optional');
  await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:'.impeccable/review/rubric-survey-optional-'+info.project.name+'.png',fullPage:true,animations:'disabled'});
  await page.getByRole('button',{name:'Not now',exact:true}).click();await expect(page.locator('.survey-reminder')).toHaveCount(0);
  await page.getByRole('button',{name:'Save draft',exact:true}).click();expect(state.writes.some(w=>w.kind==='save')).toBeTruthy();
  await page.reload();await page.locator('#sources-link').click();await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();
  await expect(page.locator('.survey-reminder')).toHaveCount(0);
});

test('taking the survey saves an edited rubric first and stays on failed save',async({page})=>{
  const state=await fixture(page,{failSave:true});await edit(page);await page.locator('#ac-0-title').fill('Unsaved synthetic criterion');
  await page.locator('[data-author-section=options]>summary').click();
  await page.getByRole('button',{name:'Take survey',exact:true}).click();
  await expect(page.locator('#author-error')).toContainText('Synthetic validation rejection');await expect(page.locator('#ac-0-title')).toHaveValue('Unsaved synthetic criterion');
  await expect(page).not.toHaveURL(/marking-survey.html/);expect(state.writes.some(w=>w.kind==='save')).toBeTruthy();
});

test('taking the survey saves valid edits and returns to the same assessment',async({page})=>{
  const state=await fixture(page);await edit(page);await page.locator('#ac-0-title').fill('Saved before survey');
  await page.locator('[data-author-section=options]>summary').click();
  await page.getByRole('button',{name:'Take survey',exact:true}).click();await expect(page).toHaveURL(/marking-survey\.html$/);
  expect(state.writes.filter(w=>w.kind==='save').at(-1).body.rubric.criteria[0].title).toBe('Saved before survey');
  await expect(page.locator('#survey-continue')).toHaveAttribute('href','setup.html?exam_id=e');
});

test('a new untouched question can open the optional survey without a blank-question validation error',async({page})=>{
  const state=await fixture(page);await edit(page);await page.locator('#author-new-question').click();
  await page.locator('[data-author-section=options]>summary').click();
  await page.getByRole('button',{name:'Take survey',exact:true}).click();await expect(page).toHaveURL(/marking-survey\.html$/);
  expect(state.writes.filter(w=>w.kind==='question')).toHaveLength(0);
});

test('rubric workspace visual evidence',async({page},info)=>{
  await fixture(page,{withSources:true});
  await page.locator('#author-rubrics').click();
  await expect(page.locator('#guide-outline')).toContainText('equal force-distance');
  const phase=process.env.MISRA_CAPTURE_PHASE || 'after';
  for(const theme of ['light','dark']) {
    if(await page.locator('html').getAttribute('data-theme')!==theme) await page.locator('#theme').click();
    await page.evaluate(()=>window.scrollTo(0,0));
    await page.screenshot({path:`.impeccable/review/rubric-${phase}-outline-${theme}-${info.project.name}.png`,fullPage:true,animations:'disabled'});
  }
  await page.locator('[data-guide-question="q"]').first().click();
  await expect(page.locator('#ac-0-title')).toHaveValue('Work calculation');
  for(const theme of ['light','dark']) {
    if(await page.locator('html').getAttribute('data-theme')!==theme) await page.locator('#theme').click();
    await page.evaluate(()=>window.scrollTo(0,0));
    await page.screenshot({path:`.impeccable/review/rubric-${phase}-editor-${theme}-${info.project.name}.png`,fullPage:true,animations:'disabled'});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  }
});

test('focused question replaces the outline and returning saves without approval',async({page})=>{
  const state=await fixture(page,{withSources:true});
  await page.locator('#author-rubrics').click();
  await page.locator('#guide-outline [data-guide-question="q"]').click();
  await expect(page.locator('#guide-outline')).toBeHidden();
  await expect(page.locator('#author-back')).toBeFocused();
  await openCriteria(page);
  await page.locator('#ac-0-title').fill('Credit for work and units');
  await page.locator('#author-back').click();
  await expect(page.locator('#native-authoring')).toBeHidden();
  await expect(page.locator('#guide-outline')).toContainText('Credit for work and units');
  expect(state.writes.filter(w=>w.kind==='save')).toHaveLength(1);
  expect(state.writes.some(w=>w.kind==='approve')).toBeFalsy();
  await page.locator('#author-new-question').click();
  await expect(page.locator('#guide-outline')).toBeHidden();
  await expect(page.locator('#author-question-text')).toBeFocused();
  await expect(page.locator('#author-question')).toHaveValue('');
});

test('failed return to whole guide retains the focused question and its edits',async({page})=>{
  const state=await fixture(page,{withSources:true,failSave:true});
  await page.locator('#author-rubrics').click();
  await page.locator('#guide-outline [data-guide-question="q"]').click();
  await openCriteria(page);
  await page.locator('#ac-0-title').fill('Keep this draft');
  await page.locator('#author-back').click();
  await expect(page.locator('#guide-outline')).toBeHidden();
  await expect(page.locator('#ac-0-title')).toHaveValue('Keep this draft');
  await expect(page.locator('#author-error')).toContainText('Synthetic validation rejection');
  await expect(page.locator('#author-state')).toContainText('Unsaved');
  expect(state.writes.some(w=>w.kind==='approve')).toBeFalsy();
});

test('criterion rows retain rules and add/remove restores keyboard focus',async({page})=>{
  const state=await fixture(page,{multipleCriteria:true});await edit(page);
  await expect(page.getByRole('heading',{name:'Scoring criteria',exact:true})).toBeVisible();
  await expect(page.locator('#ac-1-scoring')).toHaveValue('binary');
  await page.locator('#ac-1-description').fill('Award this mark for joules (J).');
  await page.getByRole('button',{name:'Add criterion',exact:true}).click();
  await expect(page.locator('#ac-2-title')).toBeFocused();
  await page.locator('#ac-2-title').fill('Temporary criterion');
  await page.locator('[data-author-remove="2"]').click();
  await expect(page.locator('#ac-1-title')).toBeFocused();
  await page.getByRole('button',{name:'Save draft',exact:true}).click();
  await expect(page.locator('#author-state')).toContainText('Draft saved');
  const saved=state.writes.find(w=>w.kind==='save').body.rubric;
  expect(saved.criteria).toHaveLength(2);
  expect(saved.criteria[1]).toMatchObject({id:'units',scoring_type:'binary',partial_credit_allowed:false,required_evidence:['Joules'],description:'Award this mark for joules (J).'});
  expect(saved.criteria[0].performance_levels).toHaveLength(1);
  expect(saved.policy.units_policy).toBe('required');
  expect(state.writes.some(w=>w.kind==='approve')).toBeFalsy();
});

test('native rubric draft preserves detailed rules and approval is explicit',async({page})=>{
  const state=await fixture(page);await edit(page);await page.locator('#ac-0-title').fill('Correct work and units');await page.getByRole('button',{name:'Save draft',exact:true}).click();await expect(page.locator('#author-state')).toContainText('Draft saved');
  const body=state.writes.find(w=>w.kind==='save').body.rubric;
  expect(body.policy.grading_approach).toBe('strict');expect(body.policy.rounding_tolerance_percent).toBe(1);expect(body.policy.alternative_methods_allowed).toBe(false);
  expect(body.criteria[0].partial_credit_allowed).toBe(false);expect(body.criteria[0].performance_levels).toHaveLength(1);expect(body.criteria[0].common_errors).toHaveLength(1);expect(body.criteria[0].id).toBe('work');expect(state.writes.some(w=>w.kind==='approve')).toBeFalsy();
  await reviewGuide(page);await page.locator('#guide-confirm').check();await page.locator('#guide-approve').click();await expect(page.locator('#guide-approval-state')).toContainText('approved');expect(state.writes.filter(w=>w.kind==='approve')).toHaveLength(1);
});
test('failed save retains inputs and invalid totals cannot be sent',async({page})=>{
  const state=await fixture(page,{failSave:true});await edit(page);await page.locator('#ac-0-points').fill('1');await page.getByRole('button',{name:'Save draft',exact:true}).click();await expect(page.locator('#author-error')).toContainText('Criteria total');expect(state.writes.some(w=>w.kind==='save')).toBeFalsy();
  await page.locator('#ac-0-points').fill('2');await page.locator('#ac-0-title').fill('Retained edit');await page.getByRole('button',{name:'Save draft',exact:true}).click();await expect(page.locator('#rubric-workspace [role="alert"]')).toContainText('Synthetic validation');await expect(page.locator('#ac-0-title')).toHaveValue('Retained edit');await expect(page.locator('#author-state')).toContainText('Unsaved');
});
test('approval failure keeps saved draft and does not falsely report approval',async({page})=>{
  await fixture(page,{failApprove:true});await edit(page);await reviewGuide(page);await page.locator('#guide-confirm').check();await page.locator('#guide-approve').click();await expect(page.locator('#guide-approval-state')).toContainText('Synthetic approval outage');await expect(page.locator('#guide-approve')).toBeDisabled();await page.locator('#guide-refresh').click();await expect(page.locator('#guide-confirm')).not.toBeChecked();
});
test('busy and unsaved rubric states protect assessment and task changes',async({page})=>{
  const state=await fixture(page,{holdSave:true});await edit(page);await page.locator('#ac-0-title').fill('Protected');await page.locator('[data-exam="e2"]').click();await answerWorkspaceDialog(page,'cancel');await expect(page.locator('#native-authoring')).toBeVisible();
  await page.getByRole('button',{name:'Save draft',exact:true}).click();await page.locator('[data-exam="e2"]').click();await expect(page.locator('#exam-title')).toHaveText('Synthetic physics pilot');await expect(page.locator('#author-foundations')).toHaveAttribute('disabled','');state.releaseSave();await expect(page.locator('#author-state')).toContainText('Draft saved');
});
test('new question requests a real initial draft, not approval',async({page})=>{
  const state=await fixture(page);await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();await expect(page.locator('#ac-0-title')).toHaveValue('Work calculation');await page.locator('#author-new-question').click();await page.locator('#author-question-text').fill('Calculate work for the given force and distance.');await page.locator('#author-max').fill('2');await openCriteria(page);await page.locator('#ac-0-title').fill('Calculation');await page.locator('#ac-0-description').fill('Use the formula and give units');await page.locator('#ac-0-points').fill('2');await page.getByRole('button',{name:'Save draft',exact:true}).click();
  await expect(page.locator('#author-question')).toHaveValue('new');expect(state.writes.find(w=>w.kind==='question').body.approve_initial_rubric).toBe(false);expect(state.writes.some(w=>w.kind==='approve')).toBeFalsy();
});
test('answer key is independently saved, guarded and explicitly approved',async({page})=>{
  const state=await fixture(page);await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();await expect(page.locator('#ac-0-title')).toHaveValue('Work calculation');await page.locator('#author-key-section>summary').click();await expect(page.locator('#key-reference')).toBeVisible();await page.locator('#key-reference').fill('W = Fd = 246 J.');
  await page.locator('[data-exam="e2"]').click();await answerWorkspaceDialog(page,'cancel');await expect(page.locator('#key-reference')).toHaveValue('W = Fd = 246 J.');await page.getByRole('button',{name:'Save answer-key draft',exact:true}).click();await expect(page.locator('#answer-key-panel')).toContainText('draft');expect(state.writes.some(w=>w.kind==='key-approve')).toBeFalsy();
  await reviewGuide(page);await page.locator('#guide-confirm').check();await page.locator('#guide-approve').click();await expect.poll(()=>state.writes.filter(w=>w.kind==='approve').length).toBe(1);expect(state.writes.filter(w=>w.kind==='key-approve')).toHaveLength(0);
});
test('native course library saves notes, reviews text and approves checked pages',async({page},info)=>{
  const state=await fixture(page);await page.locator('#manage-course-library').click();await page.locator('.material-add>summary').click();await page.locator('#material-title').fill('Synthetic teaching notes');await page.locator('#material-text').fill('W = Fd. Work is force times displacement in its direction.');await page.getByRole('button',{name:'Add material draft',exact:true}).click();await expect(page.locator('#native-library')).toContainText('Text draft saved');
  await page.getByRole('button',{name:'Review source pages',exact:true}).click();await expect(page.locator('#material-page-text')).toHaveValue('W = Fd.');await page.locator('#material-page-text').fill('Verified work: W = Fd.');await page.getByRole('button',{name:'Save page correction',exact:true}).click();await expect(page.locator('#native-library')).toContainText('Corrected transcription saved');await page.locator('#material-approved-pages').fill('1');await page.locator('[data-material-approval] [type=checkbox]').check();await page.getByRole('button',{name:'Approve selected source pages',exact:true}).click();await expect(page.locator('#native-library')).toContainText('Approved document pages: 1');expect(state.writes.find(w=>w.kind==='material-approve').body.page_indices).toEqual([0]);await expect(page.locator('#material-page-text')).toHaveAttribute('readonly','');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:`.impeccable/review/ledger-library-${info.project.name}.png`,fullPage:true,animations:'disabled'});await page.locator('#theme').click();await page.screenshot({path:`.impeccable/review/ledger-library-dark-${info.project.name}.png`,fullPage:true,animations:'disabled'});
});
test('stale question load cannot replace a newly selected assessment',async({page})=>{
  const state=await fixture(page,{holdQuestion:true});await page.locator('#author-rubrics').click();await page.locator('[data-exam="e2"]').click();state.releaseQuestion();await expect(page.locator('#exam-title')).toHaveText('Other assessment');await page.locator('#sources-link').click();await page.locator('#author-rubrics').click();await page.locator('#guide-outline [data-guide-question="q2"]').click();await expect(page.locator('#author-question-text')).toHaveValue('Other wording');
});
test('native authoring is responsive in both themes',async({page},info)=>{
  await fixture(page);await edit(page);expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();await page.evaluate(()=>{document.activeElement?.blur();window.scrollTo(0,0);});await page.screenshot({path:`.impeccable/review/ledger-authoring-${info.project.name}.png`,fullPage:true,animations:'disabled'});await page.locator('#theme').click();await page.screenshot({path:`.impeccable/review/ledger-authoring-dark-${info.project.name}.png`,fullPage:true,animations:'disabled'});
});
test('pending question read cannot overwrite the course-library task',async({page})=>{
  const state=await fixture(page,{holdQuestion:true});await page.locator('#author-rubrics').click();await page.locator('#guide-sources-tab').click();await page.locator('#manage-course-library').click();await expect(page.locator('#native-library')).toBeVisible();state.releaseQuestion();await expect(page.locator('#native-authoring')).toBeHidden();await page.locator('.material-add>summary').click();await page.locator('#material-title').fill('Retained library draft');await page.locator('#manage-course-library').click();await expect(page.locator('#material-title')).toHaveValue('Retained library draft');await expect(page.locator('#library-material-host')).not.toContainText('Sources for this question');
});
test('defined credit levels require exact unique marks and observable work',async({page},info)=>{
  const state=await fixture(page);await edit(page);
  await expect(page.locator('#ac-0-scoring')).toHaveValue('binary');
  await page.locator('#ac-0-scoring').selectOption('scaled');
  const levels=page.locator('.rubric-levels');
  await expect(levels).toHaveAttribute('open','');
  await page.getByRole('button',{name:'Save draft',exact:true}).click();
  await expect(page.locator('#author-error')).toContainText('Credit levels');
  expect(state.writes.filter(w=>w.kind==='save')).toHaveLength(0);
  for(const [i,points,description] of [[0,'2','Correct relationship, substitution and units.'],[1,'0.75','Correct relationship with missing substitution.'],[2,'0','No valid relationship is visible.']]){
    if(i>0)await levels.getByRole('button',{name:'Add credit level'}).click();
    await page.locator('#al-0-'+i+'-points').fill(points);
    await page.locator('#al-0-'+i+'-description').fill(description);
  }
  await page.locator('#al-0-2-points').fill('0.75');
  await page.getByRole('button',{name:'Save draft',exact:true}).click();
  await expect(page.locator('#author-error')).toContainText('distinct exact mark');
  expect(state.writes.filter(w=>w.kind==='save')).toHaveLength(0);
  await page.locator('#al-0-2-points').fill('0');
  await page.locator('#ac-0-points').fill('1.99');
  await expect(page.locator('#author-total')).toHaveText('1.99 / 2 marks assigned · 0.01 under');
  await reviewGuide(page);
  await expect(page.locator('#guide-review')).toBeHidden();
  await expect(page.locator('#author-error')).toContainText('Criteria total 1.99');
  await page.locator('#ac-0-points').fill('2');
  await page.getByRole('button',{name:'Save draft',exact:true}).click();
  await expect(page.locator('#author-state')).toContainText('Draft saved');
  const saved=state.writes.find(w=>w.kind==='save').body.rubric;
  expect(saved.scoring_contract).toBe('exact');
  expect(saved.criteria[0].performance_levels.map(l=>l.points_earned)).toEqual([2,.75,0]);
  expect(saved.criteria[0].performance_levels.map(l=>l.label)).toEqual(['Correct','0.75 marks','0 marks']);
  expect(saved.criteria[0].common_errors).toHaveLength(1);
  await page.evaluate(()=>window.scrollTo(0,0));
  for(const theme of ['light','dark']){
    await page.evaluate(value=>MisraTheme.set(value),theme);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
    await page.screenshot({path:`.impeccable/review/exact-rubric-${theme}-${info.project.name}.png`,fullPage:true,animations:'disabled'});
  }
});
test('AI preview preserves edits and Tab accepts only a visible field suggestion',async({page},info)=>{
  const state=await fixture(page);await edit(page);
  const description=page.locator('#ac-0-description');
  await description.fill('');
  await page.getByText('Give AI an instruction',{exact:true}).click();
  await page.locator('#author-ai-method').fill('Use W = Fd');
  await generateRubric(page);
  await expect(page.locator('#author-assist-status')).toContainText('Suggestions ready');
  const apply=page.getByRole('button',{name:'Use all suggested criteria',exact:true});
  await expect(apply).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(apply).not.toBeFocused();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(description).toHaveValue('');
  await expect(page.locator('[data-hint-for="ac-0-description"]')).toContainText('Shows the force-distance product.');
  await page.getByText('Give AI an instruction',{exact:true}).click();
  for(const theme of ['light','dark']){
    await page.evaluate(theme=>MisraTheme.set(theme),theme);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
    await page.evaluate(()=>window.scrollTo({top:0,behavior:'instant'}));
    await page.screenshot({path:`.impeccable/review/rubric-ai-${theme}-${info.project.name}.png`,fullPage:true,animations:'disabled'});
  }
  await description.focus();await page.keyboard.press('Tab');
  await expect(description).toHaveValue('Shows the force-distance product.');
  await expect(description).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(description).not.toBeFocused();
  expect(state.writes.find(w=>w.kind==='suggest').body).toMatchObject({policy:{units_policy:'required'}});
  expect(state.writes.some(w=>['save','approve'].includes(w.kind))).toBeFalsy();
  await page.locator('#author-question-text').fill('Calculate the work and show its direction.');
  await expect(page.locator('#author-assist-status')).toContainText('drafting context changed');
  await expect(page.getByRole('button',{name:'Use all suggested criteria'})).toHaveCount(0);
  await generateRubric(page);
  await page.getByRole('button',{name:'Use all suggested criteria'}).click();
  await answerWorkspaceDialog(page,'confirm');
  await expect(page.locator('#author-total')).toHaveText('2 / 2 marks assigned');
  await page.getByRole('button',{name:'Save draft',exact:true}).click();
  await expect(page.locator('#author-state')).toContainText('Draft saved');
  expect(state.writes.find(w=>w.kind==='save').body.rubric.scoring_contract).toBe('exact');
  expect(state.writes.some(w=>w.kind==='approve')).toBeFalsy();
});

test('preparing unfinished scoring rules keeps successful drafts and retries only unfinished questions',async({page})=>{
  const state=await fixture(page);
  const pending=new Set(['q','q-other']), requests=[];
  const correct={scoring_contract:'exact',criteria:[{id:'method',title:'Method',description:'Shows a valid method.',points:2,scoring_type:'binary'}],policy:{}};
  const rows=()=>['q','q-other'].map((id,i)=>({question_id:id,question_number:String(i+1),question_text:'Synthetic question '+(i+1),
    max_score:2,rubric_status:'draft',rubric:pending.has(id)?{...correct,scoring_contract:'needs_exact_scoring'}:correct,
    needs_rubric_draft:pending.has(id),errors:[],warnings:[],answer_key:{mode:'reference',reference_text:'Synthetic key'},sources:null}));
  await page.route('**/api/exams/e/marking-guide',route=>route.fulfill({json:{exam_id:'e',review_token:'a'.repeat(64),
    can_approve:!pending.size,pending_count:2,total_marks:4,errors:[],warnings:[],questions:rows()}}));
  await page.route('**/api/questions/*/draft-missing-rubric',route=>{
    const id=new URL(route.request().url()).pathname.split('/')[3];
    expect(route.request().postData()).toBeNull();
    requests.push(id);
    if(id==='q-other'&&requests.length===2)return route.fulfill({status:502,json:{detail:'Synthetic drafting interruption'}});
    pending.delete(id);
    return route.fulfill({json:{rubric_version:{question_id:id,status:'draft',rubric_json:correct}}});
  });
  await reviewGuide(page);
  const review=page.locator('#guide-review');
  await expect(review).not.toContainText('Resolve before approval');
  const prepare=review.getByRole('button',{name:'Prepare unfinished scoring rules'});
  await prepare.click();
  await answerWorkspaceDialog(page,'confirm');
  await expect(review).toContainText('Still to check: 2');
  await expect(review.locator('[data-guide-draft-failures]')).toContainText('Synthetic drafting interruption');
  await expect(review.getByRole('button',{name:'Review AI suggestions & fix question 2',exact:true})).toBeVisible();
  await expect(page.locator('#guide-approve')).toBeDisabled();
  await prepare.click();
  await answerWorkspaceDialog(page,'confirm');
  await expect(prepare).toHaveCount(0);
  await page.locator('#guide-confirm').check();
  await expect(page.locator('#guide-approve')).toBeEnabled();
  expect(requests).toEqual(['q','q-other','q-other']);
  expect(state.writes.some(w=>w.kind==='approve')).toBeFalsy();
});

for(const leave of ['button','slow response','lost connection']){
  test(`scoring preparation restores review after a ${leave}`,async({page},info)=>{
    await fixture(page,{initialDraft:true});
    await page.clock.install();
    const requests=[];
    let release;
    const waiting=new Promise(resolve=>{release=resolve;});
    const criteria=[{id:'method',title:'Method',description:'Shows a valid method.',points:2,scoring_type:'binary'}];
    const pending={scoring_contract:'needs_exact_scoring',criteria,policy:{}};
    let finished=false;
    const rows=()=>['q','q-other'].map((id,i)=>({question_id:id,question_number:String(i+2),question_text:'Synthetic question '+(i+2),
      max_score:2,rubric_status:'draft',rubric:i===0&&finished?{...pending,scoring_contract:'exact'}:pending,
      needs_rubric_draft:i!==0||!finished,errors:[],warnings:[],answer_key:{mode:'reference',reference_text:'Synthetic key'},sources:null}));
    await page.route('**/api/exams/e/marking-guide',route=>route.fulfill({json:{exam_id:'e',review_token:'a'.repeat(64),
      can_approve:false,pending_count:2,total_marks:4,errors:[],warnings:[],questions:rows()}}));
    await page.route('**/api/questions/*/draft-missing-rubric',async route=>{
      const id=new URL(route.request().url()).pathname.split('/')[3];
      requests.push(id);
      await waiting;
      if(leave==='lost connection')return route.abort('timedout');
      finished=true;
      return route.fulfill({json:{rubric_version:{question_id:id,status:'draft',rubric_json:{...pending,scoring_contract:'exact'}}}});
    });
    await reviewGuide(page);
    const review=page.locator('#guide-review');
    const prepare=review.getByRole('button',{name:'Prepare unfinished scoring rules'});
    await prepare.click();
    await answerWorkspaceDialog(page,'confirm');
    await expect(review).toContainText('Drafting question 2 · 1 of 2');
    await expect(prepare).toBeDisabled();
    await expect(review.getByRole('button',{name:'Stop waiting'})).toBeVisible();
    await expect(page.locator('#guide-approve')).toBeDisabled();
    if(leave==='lost connection'){
      release();
      await expect(review).toContainText('The server did not confirm a draft');
      await expect(review.getByRole('button',{name:'Open question 2',exact:true})).toBeVisible();
      expect(requests).toEqual(['q']);
      return;
    }
    if(leave==='button')await review.getByRole('button',{name:'Stop waiting'}).click();
    else await page.clock.fastForward(61_000);
    await expect(review).toContainText('You can review now');
    await expect(prepare).toBeDisabled();
    const open=review.getByRole('button',{name:'Open current question'});
    await expect(open).toBeVisible();
    if(leave==='slow response'){
      const panel=review.getByRole('region',{name:'Draft rubrics with AI'});
      for(const theme of ['light','dark']){
        await page.evaluate(value=>MisraTheme.set(value),theme);
        expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
        await panel.screenshot({path:`.impeccable/review/rubric-wait-${theme}-${info.project.name}.png`,animations:'disabled'});
      }
    }
    await open.click();
    const description=page.locator('#ac-0-description');
    await page.locator('.manual-rubric-details>summary').click();
    await description.fill('Keep this unsaved criterion.');
    release();
    await expect(page.locator('#guide-outline [data-guide-draft-status]')).toContainText('1 rubric saved for review.');
    await expect(description).toHaveValue('Keep this unsaved criterion.');
    expect(requests).toEqual(['q']);
  });
}

test('the rubric assistant uses the current key and drops previews when key history changes',async({page})=>{
  const state=await fixture(page,{initialDraft:true});
  const key={version_number:2,mode:'reference',reference_text:'Current worked answer.',
    acceptable_answers:[],document_refs:[],status:'approved',id:'key-current',drafting_revision:'a'.repeat(64)};
  await page.route('**/api/questions/q/answer-key-versions',route=>route.fulfill({json:[
    key,{...key,id:'key-old',version_number:1,status:'superseded',reference_text:'Older answer.'},
  ]}));
  await page.locator('#author-rubrics').click();
  await page.locator('#guide-outline [data-guide-question="q"]').click();
  await page.locator('#author-key-section>summary').click();
  await page.locator('.key-history>summary').click();
  await page.getByRole('button',{name:'Version 1 · superseded',exact:true}).click();
  await expect(page.locator('#key-reference')).toHaveValue('Older answer.');
  await generateRubric(page);
  await expect(page.locator('#author-assist-status')).toContainText('Open the current answer-key version');
  expect(state.writes).toHaveLength(0);
  await page.locator('.key-history>summary').click();
  await page.getByRole('button',{name:'Version 2 · approved',exact:true}).click();
  await generateRubric(page);
  await expect(page.getByRole('region',{name:'AI proposal'})).toBeVisible();
  await page.locator('.key-history>summary').click();
  await page.getByRole('button',{name:'Version 1 · superseded',exact:true}).click();
  await expect(page.getByRole('region',{name:'AI proposal'})).toHaveCount(0);
  expect(state.writes.map(write=>write.kind)).toEqual(['suggest']);
  expect(state.writes[0].body.preview_answer_key).toEqual({revision:'a'.repeat(64)});
});

test('a key changed in another tab can reload without losing rubric edits',async({page})=>{
  await fixture(page,{initialDraft:true});
  let revision='a'.repeat(64);
  let previews=0;
  await page.route('**/api/questions/q/answer-key-versions',route=>route.fulfill({json:[
    {id:'key-draft',version_number:1,mode:'reference',reference_text:revision.startsWith('a')?'Old answer.':'Updated answer.',
      acceptable_answers:[],document_refs:[],status:'draft',drafting_revision:revision},
  ]}));
  await page.route('**/api/questions/q/rubric-preview',route=>{
    previews++;
    if(route.request().postDataJSON().preview_answer_key.revision!==revision){
      return route.fulfill({status:409,json:{detail:{code:'answer_key_changed',message:'The saved key changed. Reload the answer key before drafting again.'}}});
    }
    return route.fulfill({json:{question_id:'q',rubric:{scoring_contract:'exact',max_score:2,criteria:[
      {id:'work',title:'Updated method',description:'Checks the current worked answer.',points:2,scoring_type:'binary',performance_levels:[]},
    ]}}});
  });
  await page.locator('#author-rubrics').click();
  await page.locator('#guide-outline [data-guide-question="q"]').click();
  await openCriteria(page);
  await page.locator('#ac-0-description').fill('Keep this unsaved definition.');
  revision='b'.repeat(64);
  await generateRubric(page);
  await expect(page.locator('#author-assist-status')).toContainText('The saved key changed');
  await expect(page.getByRole('region',{name:'AI proposal'})).toHaveCount(0);
  await page.getByRole('button',{name:'Reload answer key',exact:true}).click();
  await expect(page.locator('#key-reference')).toHaveValue('Updated answer.');
  await expect(page.locator('#ac-0-description')).toHaveValue('Keep this unsaved definition.');
  await generateRubric(page);
  await expect(page.getByRole('region',{name:'AI proposal'})).toContainText('Updated method');
  await page.route('**/api/questions/q/answer-key-versions/key-draft',route=>{
    expect(route.request().postDataJSON()).toMatchObject({
      expected_drafting_revision:'b'.repeat(64),reference_text:'Keep this unsaved answer key.',
    });
    return route.fulfill({status:409,json:{detail:{code:'answer_key_changed'}}});
  });
  await page.locator('#key-reference').fill('Keep this unsaved answer key.');
  await generateRubric(page);
  await expect(page.locator('#author-assist-status')).toContainText('Keep a copy of your edits');
  await expect(page.locator('#key-reference')).toHaveValue('Keep this unsaved answer key.');
  await expect(page.getByRole('region',{name:'AI proposal'})).toHaveCount(0);
  expect(previews).toBe(2);
});

test('a failed draft retries safely and Tab fills an imported question without saving',async({page},info)=>{
  const state=await fixture(page,{initialDraft:true,setupRoute:true,pendingRubric:true});
  let requests=0;
  await page.route('**/api/questions/q/rubric-preview',route=>{
    if(++requests===2)return route.fulfill({status:502,json:{detail:'The draft assigned 1 of 2 marks.'}});
    return route.fulfill({json:{question_id:'q',rubric:{scoring_contract:'exact',max_score:2,criteria:[
      {id:'new-method',title:'Calculation',description:'Shows W = 82 × 3.',points:1,scoring_type:'binary',performance_levels:[]},
      {id:'new-result',title:'Result and units',description:'States 246 J.',points:1,scoring_type:'binary',performance_levels:[]},
    ]}}});
  });
  await page.locator('#guide-outline [data-guide-question="q"]').click();
  await generateRubric(page);
  const accept=page.getByRole('button',{name:'Use all suggested criteria',exact:true});
  await expect(accept).toBeFocused();
  await generateRubric(page);
  await expect(page.locator('#author-assist-status')).toContainText('The draft assigned 1 of 2 marks.');
  await expect(accept).toHaveCount(0);
  await expect(page.locator('#author-question-text')).toHaveValue('Calculate work for 82 N acting through 3 m.');
  await generateRubric(page);
  await expect(accept).toBeFocused();
  await expect(page.locator('#builder-tab-hint')).toHaveText('Tab to accept');
  for(const theme of ['light','dark']){
    await page.evaluate(value=>MisraTheme.set(value),theme);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
    await page.evaluate(()=>window.scrollTo({top:0,behavior:'instant'}));
    await page.screenshot({path:`.impeccable/review/rubric-builder-${theme}-${info.project.name}.png`,animations:'disabled',fullPage:true});
  }
  await accept.focus();
  await page.keyboard.press('Tab');
  await expect(page.locator('#ac-0-title')).toHaveValue('Calculation');
  await expect(page.locator('#author-total')).toHaveText('2 / 2 marks assigned');
  await expect(page.locator('#author-state')).toContainText('Unsaved changes');
  expect(state.writes).toHaveLength(0);
});

test('a key change discards a pending AI preview',async({page})=>{
  await fixture(page);await edit(page);
  let started=false,release;
  const gate=new Promise(resolve=>{release=resolve;});
  await page.route('**/api/questions/q/rubric-preview',async route=>{
    started=true;await gate;
    await route.fulfill({json:{question_id:'q',rubric:{scoring_contract:'exact',max_score:2,criteria:[
      {id:'work',title:'Work calculation',description:'Uses the previous key.',points:2,scoring_type:'binary',performance_levels:[]},
    ]}}});
  });
  await generateRubric(page);
  await expect.poll(()=>started).toBe(true);
  await page.locator('#answer-key-panel').dispatchEvent('input');
  release();
  await expect(page.locator('#author-assist-status')).toContainText('answer key changed while drafting');
  await expect(page.getByRole('button',{name:'Use all suggested criteria'})).toHaveCount(0);
  await expect(page.locator('#ac-0-description')).toHaveValue('Use W = Fd with units');
});
test('uncertain new-question acceptance blocks duplicate creation until reloaded',async({page})=>{
  const state=await fixture(page,{failCreate:true});await page.locator('#author-rubrics').click();await page.locator('[data-guide-question="q"]').first().click();await expect(page.locator('#ac-0-title')).toHaveValue('Work calculation');await page.locator('#author-new-question').click();await page.locator('#author-question-text').fill('Synthetic new question');await openCriteria(page);await page.locator('#ac-0-title').fill('Work');await page.locator('#ac-0-description').fill('Credit for the result');await page.getByRole('button',{name:'Save draft',exact:true}).click();await expect(page.locator('#author-state')).toContainText('Reload questions');await expect(page.getByRole('button',{name:'Save draft',exact:true})).toBeDisabled();expect(state.writes.filter(w=>w.kind==='question')).toHaveLength(1);
});

test('source-led whole guide has one approval and automatically saves edited credit',async({page},info)=>{
  const state=await fixture(page,{withSources:true});await expect(page.locator('#guide-sources-stage')).toBeVisible();await expect(page.locator('#assessment-sources-host')).toContainText('Synthetic chapter: work and energy');await expect(page.locator('[data-default-approve]')).toBeHidden();
  await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:`.impeccable/review/assessment-guide-sources-${info.project.name}.png`,fullPage:true,animations:'disabled'});await page.locator('#theme').click();await page.screenshot({path:`.impeccable/review/assessment-guide-sources-dark-${info.project.name}.png`,fullPage:true,animations:'disabled'});await page.locator('#theme').click();
  await page.locator('#author-rubrics').click();await expect(page.locator('#guide-outline')).toContainText('equal force-distance');await expect(page.locator('#native-authoring')).toBeHidden();await expect(page.locator('#guide-total')).toContainText('2 questions');await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:`.impeccable/review/assessment-guide-outline-${info.project.name}.png`,fullPage:true,animations:'disabled'});await page.locator('#theme').click();await page.screenshot({path:`.impeccable/review/assessment-guide-outline-dark-${info.project.name}.png`,fullPage:true,animations:'disabled'});await page.locator('#theme').click();
  await page.locator('#guide-outline [data-guide-question="q"]').click();await expect(page.locator('[data-author-approve]')).toHaveCount(0);await openCriteria(page);await page.locator('#ac-0-title').fill('Correct method and units');await reviewGuide(page);await expect(page.locator('#guide-review')).toBeVisible();expect(state.writes.filter(w=>w.kind==='save')).toHaveLength(1);expect(state.writes.filter(w=>w.kind==='approve')).toHaveLength(0);await expect(page.locator('#guide-approve')).toBeDisabled();await page.locator('#guide-expand').click();await expect(page.locator('#guide-expand')).toHaveAttribute('aria-expanded','true');await expect(page.locator('#guide-review-content')).toContainText('Synthetic chapter: work and energy');await expect(page.locator('#guide-review-content')).toContainText('Correct method and units');
  await page.locator('.guide-credit-review>summary').filter({hasText:'Evidence and common mistakes'}).first().click();await expect(page.locator('#guide-review-content')).toContainText('Full or zero');await expect(page.locator('#guide-review-content')).toContainText('Arithmetic error');await expect(page.locator('#guide-review-content')).toContainText('Equivalent rearrangement');await page.locator('.guide-credit-review>summary').filter({hasText:'Retained rubric references & notes'}).first().click();await expect(page.locator('#guide-review-content')).toContainText('Synthetic instructor note');await expect(page.locator('#guide-review-content')).toContainText('Equivalent force-distance product');await expect(page.locator('#guide-review-content')).toContainText('image text required');expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:`.impeccable/review/assessment-guide-review-${info.project.name}.png`,fullPage:true,animations:'disabled'});await page.locator('#theme').click();await page.screenshot({path:`.impeccable/review/assessment-guide-review-dark-${info.project.name}.png`,fullPage:true,animations:'disabled'});
  await page.locator('#guide-confirm').check();await page.locator('#guide-approve').click();await expect(page.locator('#guide-approval-state')).toContainText('approved');expect(state.writes.filter(w=>w.kind==='approve')).toHaveLength(1);expect(state.writes.filter(w=>w.kind==='key-approve')).toHaveLength(0);
});

test('invalid unsaved criteria keep the instructor in editing and never approve',async({page})=>{
  const state=await fixture(page,{withSources:true});await page.locator('#author-rubrics').click();await page.locator('#guide-outline [data-guide-question="q"]').click();await openCriteria(page);await page.locator('#ac-0-points').fill('1');await reviewGuide(page);await expect(page.locator('#guide-review')).toBeHidden();await expect(page.locator('#author-error')).toContainText('Criteria total');await expect(page.locator('#ac-0-points')).toHaveValue('1');expect(state.writes.filter(w=>w.kind==='approve')).toHaveLength(0);
});
