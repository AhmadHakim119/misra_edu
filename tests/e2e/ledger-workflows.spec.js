const {staticWorkspace}=require('./fixtures/static-workspace');
const {answerWorkspaceDialog}=require('./fixtures/workspace-dialog');
const {test,expect}=require('@playwright/test');
const file=name=>({name,mimeType:'application/pdf',buffer:Buffer.from('Synthetic API upload fixture; not a real PDF')});
async function fixture(page,{blocked=false,uploadStatus=202,holdUpload=false,holdSources=false,pollFails=false,uploadShape='normal',template=false,ownershipIssues=[],rasterReview=[],startPage='index',holdOldPaperList=false,hideUploadedPapers=false}={}) {
  await staticWorkspace(page);
  const writes=[];let releaseUpload,releaseSources,releaseOldPaperList,knownJobs=[],oldPaperListStarted=false;
  const uploadGate=new Promise(r=>releaseUpload=r),sourceGate=new Promise(r=>releaseSources=r);
  const paperListGate=new Promise(r=>releaseOldPaperList=r);
  const versions={e:[],e2:[]};
  await page.route('**/api/**',async route=>{
    const request=route.request(),p=new URL(request.url()).pathname.replace('/api','');let body={};
    if(p==='/auth/me') body={id:'u',role:'teacher'};
    else if(p==='/exams') body=[{id:'e',course_id:'c',title:'Work & energy',course_code:'TEST',submission_count:0},{id:'e2',course_id:'c',title:'Other assessment',submission_count:0}];
    else if(p==='/submissions') {
      if(knownJobs.length && holdOldPaperList && !oldPaperListStarted) {
        oldPaperListStarted=true;await paperListGate;
        return route.fulfill({json:[],headers:{'x-misra-test-stale-papers':'yes'}});
      }
      body=knownJobs.length && !hideUploadedPapers ? [{id:'s',exam_id:'e',page_count:1,extracted_student_name:'Synthetic paper',grading_summary:{complete:false},readiness:{bulk_grading_allowed:false}}] : [];
    }
    else if(p==='/results/s') body={submission:{id:'s',exam_id:'e',page_count:1},answers:[]};
    else if(p==='/submissions/s/extraction-review') body={submission:{id:'s',exam_id:'e',page_count:1},questions:[],readiness:{bulk_grading_allowed:false}};
    else if(p==='/jobs') body={items:knownJobs};
    else if(p==='/courses/c/materials') {if(holdSources) await sourceGate;body=[{id:'m',title:'Synthetic chapter',versions:[{id:'v',version_number:1,status:'approved',page_count:3,approved_page_indices:[0,1]}]}];}
    else if(p.endsWith('/setup-readiness')) body={ready:!blocked,template_id:template ? 'template' : null,message:blocked ? 'Rubric approval is missing.' : 'Approved definitions checked.',questions:[{question_id:'q',question_number:'1',max_score:2,approved:!blocked,rubric_version:1,answer_key_version:1,errors:blocked ? ['Approve the rubric first.'] : [],warnings:[]}]};
    else if(p.endsWith('/batch-split-preview')) {
      writes.push({kind:'preview',body:request.postData()});
      body={preview_id:'scan',template_id:'template',page_count:4,page_ranges:[[1,2],[3,4]],ownership_issues:ownershipIssues,raster_review:rasterReview,reasons:[]};
    } else if(p.endsWith('/batch-split-preview/scan/roster')) {
      body=[{id:'student',number:'00123',name:'Sample Student'}];
    } else if(p.endsWith('/batch-split-preview/scan/papers/1/ownership')) {
      writes.push({kind:'verify',body:request.postData()});
      if(writes.filter(write=>write.kind==='verify').length===1)return route.fulfill({status:422,json:{detail:'The verified PDF differs from scan pages 2.'}});
      body={preview_id:'scan',template_id:'template',page_count:4,page_ranges:[[1,2],[3,4]],ownership_issues:[],
        raster_review:[{page_range:[1,2],student_id:'student'}],reasons:[]};
    } else if(p.endsWith('/batch-split-preview/scan/confirm')) {
      writes.push({kind:'confirm',body:request.postData()});
      if(writes.filter(write=>write.kind==='confirm').length===1)return route.fulfill({status:422,json:{detail:'A proposed paper contains different student IDs.'}});
      if(request.postData().includes('name="manual_marking"'))return route.fulfill({status:202,json:{batch_id:'b',status:'completed',job:null}});
      return route.fulfill({status:202,json:{batch_id:'b',job:{id:'j',batch_id:'b',status:'queued'}}});
    }
    else if(p.endsWith('/marking-guide'))body={exam_id:p.split('/')[2],review_token:'a'.repeat(64),can_approve:true,pending_count:versions[p.split('/')[2]].some(v=>v.status==='draft') ? 1 : 0,total_marks:2,errors:[],warnings:[],questions:[{question_id:'q',question_number:'1',question_text:'Synthetic work question',max_score:2,rubric_status:'approved',rubric:{criteria:[{title:'Work',description:'Use W=Fd',points:2}],policy:{}},answer_key:{mode:'no_fixed_answer'},source_exception:null,sources:null,source_references:[],errors:[],warnings:[]}]};
    else if(p.endsWith('/marking-guide/approve')){const id=p.split('/')[2];writes.push({kind:'approve',exam:id});versions[id][0].status='approved';body={exam_id:id,approved_version_ids:['scope'],message:'Assessment guide approved.'};}
    else if(p.includes('/material-scopes')) {
      const id=p.split('/')[2];
      if(request.method()==='GET') body={versions:versions[id],questions:[{question_number:'1',origin:versions[id].some(v=>v.status==='approved') ? 'assessment' : 'none'}]};
      else if(p.endsWith('/approve')) {writes.push({kind:'approve',exam:id});versions[id][0].status='approved';body=versions[id][0];}
      else {const value=request.postDataJSON();writes.push({kind:'source',exam:id,body:value});body={id:'scope',status:'draft',version_number:1,...value};versions[id].unshift(body);}
    } else if(p==='/upload-exam' || p==='/upload-batch') {
      writes.push({kind:'upload',path:p,body:request.postData()});if(holdUpload) await uploadGate;
      if(uploadStatus!==202) return route.fulfill({status:uploadStatus,json:{detail:'Synthetic upload rejection'}});
      body=p==='/upload-exam' ? {submission:{id:'s'},job:{id:'j',submission_id:'s',status:'queued'}} : {batch_id:'b',job:{id:'j',batch_id:'b',status:'queued'}};
      if(uploadShape==='expired')body.submission={};
      if(uploadShape==='missing'){body.submission={};delete body.job.submission_id;}
      if(uploadShape==='conflict')body.submission={id:'other'};
      knownJobs=[{...body.job,exam_id:'e',job_type:p==='/upload-exam' ? 'ocr_submission' : 'ocr_batch',status:'completed'}];
    } else if(p==='/jobs/j') {if(pollFails) return route.fulfill({status:503,json:{detail:'Synthetic progress outage'}});body={id:'j',status:'completed',progress_percent:100,progress_message:'Inspect the saved results.'};}
    await route.fulfill({json:body});
  });
  await page.goto(`/app/${startPage}.html?exam_id=e`);await expect(page.locator('#exam-title')).toHaveText('Work & energy');
  return {writes,releaseUpload,releaseSources,releaseOldPaperList,showUploadedPapers:()=>{hideUploadedPapers=false;}};
}
test('exam workflow links follow the selected assessment',async({page})=>{
  await fixture(page);
  await page.locator('[data-exam="e2"]').click();
  await expect(page.locator('#exam-title')).toHaveText('Other assessment');

  const navigation=page.getByRole('navigation',{name:'Exam workflow'});
  await expect(navigation.getByRole('link',{name:/Upload papers/})).toHaveAttribute('href','upload.html?exam_id=e2');
  await expect(navigation.getByRole('link',{name:/Grade & review/})).toHaveAttribute('href','grading.html?exam_id=e2');
  await expect(navigation.getByRole('link',{name:/Export grades/})).toHaveAttribute('href','results.html?exam_id=e2');
  await expect(page.locator('#resolve-identities')).toHaveAttribute('href','identities.html?exam_id=e2');
  await navigation.getByRole('link',{name:/Upload papers/}).click();
  await expect(page.locator('#ledger-upload')).toBeVisible();
  await expect(page.locator('#exam-title')).toHaveText('Other assessment');
});

test('Upload papers fits the viewport in light and dark themes',async({page},info)=>{
  await fixture(page,{startPage:'upload'});
  await expect(page.locator('#ledger-upload')).toBeVisible();
  await expect(page.locator('#ledger-readiness')).toHaveText('Approved definitions checked.');
  for(const theme of ['light','dark']){
    await page.evaluate(value=>MisraTheme.set(value),theme);
    await expect(page.locator('html')).toHaveAttribute('data-theme',theme);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
    if(process.env.MISRA_UPLOAD_CAPTURE)await page.screenshot({path:`${process.env.MISRA_UPLOAD_CAPTURE}/${info.project.name}-${theme}.png`,fullPage:true,animations:'disabled'});
  }
  const picker=page.getByRole('button',{name:'Choose files',exact:true});
  await picker.scrollIntoViewIfNeeded();
  expect(await picker.evaluate(button=>{
    const bounds=button.getBoundingClientRect();
    return button.contains(document.elementFromPoint(bounds.left+bounds.width/2,bounds.top+bounds.height/2));
  })).toBeTruthy();
  await page.locator('#app-language').click();
  await expect(page.locator('html')).toHaveAttribute('dir','rtl');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
});

test('student upload accepts a Word paper',async({page})=>{
  const state=await fixture(page,{startPage:'upload'});
  const input=page.locator('#ledger-files');
  await expect(input).toHaveAttribute('accept',/\.docx/);
  await input.setInputFiles(file('Word-paper.docx'));
  await expect(page.locator('#upload-selection')).toContainText('Word-paper.docx');
  await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');
  expect(state.writes.filter(item=>item.kind==='upload').map(item=>item.path)).toEqual(['/upload-exam']);
});
async function syntheticDrop(page,names) {
  return page.evaluateHandle(files=>{
    const data=new DataTransfer();
    for(const name of files)data.items.add(new File(['Synthetic scanned paper'],name,{type:'application/pdf'}));
    return data;
  },names);
}
test('Upload papers accepts page-wide drops, keeps the selection locked and opens the picker by keyboard',async({page})=>{
  const state=await fixture(page,{startPage:'upload'});
  await expect(page.locator('#ledger-readiness')).toHaveText('Approved definitions checked.');
  const picker=page.getByRole('button',{name:'Choose files',exact:true});
  await expect(picker).toBeEnabled();
  const [chooser]=await Promise.all([page.waitForEvent('filechooser'),picker.press('Enter')]);
  await chooser.setFiles(file('keyboard.pdf'));
  await expect(page.locator('#upload-selection')).toContainText('keyboard.pdf');
  await expect(page.locator('#ledger-upload-submit')).toBeFocused();
  await page.getByRole('button',{name:'Clear selection',exact:true}).click();
  await expect(picker).toBeFocused();

  const heading=page.locator('#exam-title');
  const invalid=await syntheticDrop(page,['bad.txt']);
  await heading.dispatchEvent('drop',{dataTransfer:invalid});
  await expect(page.locator('#upload-error')).toContainText('No files were selected.');
  const batch=await syntheticDrop(page,['paper-a.pdf','paper-b.pdf']);
  await heading.dispatchEvent('dragover',{dataTransfer:batch});
  await expect(page.locator('#upload-drop')).toHaveClass(/dragging/);
  const child=await page.locator('#upload-hint').elementHandle();
  await heading.dispatchEvent('dragleave',{dataTransfer:batch,relatedTarget:child});
  await expect(page.locator('#upload-drop')).toHaveClass(/dragging/);
  await heading.dispatchEvent('drop',{dataTransfer:batch});
  await expect(page.getByRole('button',{name:'Batch',exact:true})).toHaveAttribute('aria-pressed','true');
  await expect(page.locator('#upload-selection li')).toHaveCount(2);
  expect(state.writes).toHaveLength(0);
  await heading.dispatchEvent('drop',{dataTransfer:await syntheticDrop(page,['ignored.pdf'])});
  await expect(page.locator('#upload-selection')).not.toContainText('ignored.pdf');
  await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');
  await expect(page.locator('#upload-drop')).toBeHidden();
  expect(state.writes.filter(item=>item.kind==='upload').map(item=>item.path)).toEqual(['/upload-batch']);
});
test('Upload papers keeps the newest paper list when an older refresh finishes late',async({page})=>{
  const state=await fixture(page,{startPage:'upload',holdOldPaperList:true});
  await page.locator('#ledger-files').setInputFiles(file('synthetic.pdf'));
  await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');
  await expect(page.locator('#paper-list [data-paper="s"]')).toHaveCount(1);
  await expect(page.locator('#assessment-list [data-exam="e"] small')).toHaveText('TEST · 1 paper');
  const stale=page.waitForResponse(response=>response.headers()['x-misra-test-stale-papers']==='yes');
  state.releaseOldPaperList();
  await (await stale).finished();
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  await expect(page.locator('#paper-list [data-paper="s"]')).toHaveCount(1);
  await expect(page.locator('#assessment-list [data-exam="e"] small')).toHaveText('TEST · 1 paper');
});
test('Upload papers keeps the accepted status until an empty paper list reconciles',async({page})=>{
  const state=await fixture(page,{startPage:'upload',hideUploadedPapers:true});
  await page.locator('#ledger-files').setInputFiles(file('synthetic.pdf'));
  await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');
  await expect(page.getByRole('link',{name:/Grade & review/})).toHaveAttribute('href',/job_id=j/);
  await page.getByRole('button',{name:'Back to papers',exact:true}).click();
  await expect(page).toHaveURL(/grading\.html$/);
  await expect.poll(()=>page.evaluate(()=>MisraWorkspace.currentURL().searchParams.get('job_id'))).toBe('j');
  await expect(page.locator('#paper-list')).toContainText('Upload accepted. The paper list is updating.');
  state.showUploadedPapers();
  await page.getByRole('button',{name:'Refresh papers',exact:true}).click();
  await expect(page.locator('#paper-list')).toContainText('Synthetic paper');
  expect(state.writes.filter(item=>item.kind==='upload')).toHaveLength(1);
});
test('template batch uses saved preview and keeps the selection after a rejected confirmation',async({page},info)=>{
  const state=await fixture(page,{template:true});
  await page.locator('#upload-link').click();
  await page.locator('[data-ledger-upload-mode="batch"]').click();
  await page.locator('#ledger-files').setInputFiles(file('synthetic-scan.pdf'));
  await page.locator('#ledger-upload-submit').click();
  await expect(page.getByText('Review the suggested student papers')).toBeVisible();
  expect(state.writes[0].body).toContain('name="save_for_confirmation"');
  const ownership=page.getByLabel('I checked page ownership in the original scan');
  await expect(page.locator('#ledger-upload-submit')).toBeDisabled();
  await ownership.check();
  await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-error')).toContainText('different student IDs');
  await expect(page.locator('#batch-ranges')).toHaveValue('1-2, 3-4');
  await expect(page.locator('#ledger-files')).toBeDisabled();
  await page.screenshot({path:info.outputPath('scan-after-light.png'),fullPage:true});
  await page.evaluate(()=>MisraTheme.set('dark'));
  await page.screenshot({path:info.outputPath('scan-after-dark.png'),fullPage:true});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');
  expect(state.writes.map(write=>write.kind)).toEqual(['preview','confirm','confirm']);
});
test('raster batch verifies a roster paper against the original pages',async({page},info)=>{
  const state=await fixture(page,{template:true,ownershipIssues:[{code:'missing_page_owner',pages:[1,2]}],
    rasterReview:[{page_range:[1,2],student_id:null}]});
  await page.locator('#upload-link').click();
  await page.locator('[data-ledger-upload-mode="batch"]').click();
  await page.locator('#ledger-files').setInputFiles(file('raster-scan.pdf'));
  await page.locator('#ledger-upload-submit').click();
  await expect(page.getByRole('link',{name:'Open original paper pages (new tab)'})).toHaveAttribute('href',/#page=1$/);
  await expect(page.locator('#ledger-upload-submit')).toBeDisabled();
  await page.getByLabel('Roster student').selectOption('student');
  await page.getByLabel('Verified reference PDF').setInputFiles(file('wrong-reference.pdf'));
  const verify=page.getByRole('button',{name:'Compare pages and verify'});
  await expect(verify).toBeDisabled();
  await page.getByLabel('This copy was verified independently of the combined scan').check();
  await verify.click();
  await expect(page.locator('#raster-status')).toHaveText('The verified PDF differs from scan pages 2.');
  await expect(page.getByLabel('Roster student')).toHaveValue('student');
  await expect(page.locator('#ledger-upload-submit')).toBeDisabled();
  await page.locator('#raster-review').screenshot({path:info.outputPath('raster-mismatch-light.png')});
  await page.evaluate(()=>MisraTheme.set('dark'));
  await page.getByLabel('Verified reference PDF').setInputFiles(file('verified-copy.pdf'));
  await verify.click();
  await expect(page.locator('#raster-status')).toHaveText('Ownership verified.');
  await page.locator('#raster-review').screenshot({path:info.outputPath('raster-verified-dark.png')});
  await page.getByLabel('I checked page ownership in the original scan').check();
  await expect(page.locator('#ledger-upload-submit')).toBeEnabled();
  expect(state.writes.map(write=>write.kind)).toEqual(['preview','verify','verify']);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
});
test('template batch can start manual marking without an OCR job',async({page},info)=>{
  const state=await fixture(page,{template:true,startPage:'upload'});
  await page.locator('[data-ledger-upload-mode="batch"]').click();
  await page.locator('#ledger-files').setInputFiles(file('manual-scan.pdf'));
  const submit=page.locator('#ledger-upload-submit');
  await submit.click();
  const manual=page.getByLabel('Skip OCR and mark by question');
  await manual.check();
  await expect(submit).toBeDisabled();
  await page.getByLabel('I checked page ownership in the original scan').check();
  await expect(submit).toHaveText('Confirm papers for manual marking');
  await page.locator('#ledger-upload-form').screenshot({path:info.outputPath('scan-manual-light.png')});
  await page.evaluate(()=>MisraTheme.set('dark'));
  await page.locator('#ledger-upload-form').screenshot({path:info.outputPath('scan-manual-dark.png')});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  await submit.click();
  await expect(page.locator('#upload-error')).toContainText('different student IDs');
  await expect(manual).toBeChecked();
  await submit.click();
  await expect(page.locator('#upload-accepted')).toContainText('Papers ready for manual marking');
  await expect(page.locator('#upload-accepted').getByRole('link',{name:'Mark by question'})).toHaveAttribute('href','grading.html?view=manual&exam_id=e');
  expect(state.writes.map(write=>write.kind)).toEqual(['preview','confirm','confirm']);
  expect(state.writes.at(-1).body).toContain('name="manual_marking"');
});
test('template batch keeps unresolved page ownership from confirming',async({page},info)=>{
  const state=await fixture(page,{template:true,ownershipIssues:[{code:'conflicting_page_owners',pages:[1,2]}]});
  await page.locator('#upload-link').click();
  await page.locator('[data-ledger-upload-mode="batch"]').click();
  await page.locator('#ledger-files').setInputFiles(file('synthetic-mixed-scan.pdf'));
  await page.locator('#ledger-upload-submit').click();
  const preview=page.locator('#upload-accepted');
  await expect(preview).toContainText('Different student IDs in pages 1, 2');
  await expect(page.getByLabel('I checked page ownership in the original scan')).toBeDisabled();
  await expect(page.locator('#ledger-upload-submit')).toBeDisabled();
  expect(state.writes.map(write=>write.kind)).toEqual(['preview']);
  await preview.screenshot({path:info.outputPath('mixed-scan-light.png')});
  await page.evaluate(()=>MisraTheme.set('dark'));
  await preview.screenshot({path:info.outputPath('mixed-scan-dark.png')});
  await page.locator('#clear-upload').click();
  await expect(preview).toBeEmpty();
});
test('single upload locks selection, opens the complete extraction and restores the accepted job',async({page})=>{
  const state=await fixture(page);await page.locator('#upload-link').click();
  await expect(page.locator('#ledger-readiness')).toContainText('Approved definitions');
  await page.locator('#ledger-files').setInputFiles(file('paper.pdf'));
  await expect(page.locator('#ledger-files')).toBeDisabled();await expect(page.locator('[data-ledger-upload-mode="batch"]')).toBeDisabled();
  await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');
  await expect(page.locator('#ledger-upload-submit')).toBeDisabled();expect(state.writes.filter(w=>w.kind==='upload')).toHaveLength(1);
  await page.getByRole('button',{name:'Open extracted paper',exact:true}).click();await expect(page).toHaveURL(/extraction\.html$/);
  await page.goto('/app/index.html?exam_id=e&view=upload&job_id=j');
  await page.locator('#upload-link').click();await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');
  await expect(page).toHaveURL(/view=upload$/);await page.reload();await expect(page.locator('#ledger-upload')).toBeVisible();await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');await expect(page.locator('#ledger-files')).toBeDisabled();expect(state.writes.filter(w=>w.kind==='upload')).toHaveLength(1);
  await page.getByRole('button',{name:'Back to papers',exact:true}).click();await expect(page.locator('#ledger-upload')).toBeHidden();
  await page.locator('#upload-link').click();await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');
  await page.locator('#upload-another').click();await expect(page.locator('#ledger-files')).toBeEnabled();
});
test('batch upload sends named files and accepts splitting only one combined PDF',async({page})=>{
  const state=await fixture(page);await page.locator('#upload-link').click();await page.locator('[data-ledger-upload-mode="batch"]').click();
  await page.locator('#ledger-files').setInputFiles([file('one.pdf'),file('two.pdf')]);await page.locator('#ledger-split').fill('2');await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-error')).toContainText('one combined PDF');expect(state.writes).toHaveLength(0);
  await page.locator('#ledger-split').fill('');await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');
  expect(state.writes[0].path).toBe('/upload-batch');expect(state.writes[0].body).toContain('name="files"');expect(state.writes[0].body).toContain('name="exam_id"');
});

test('a durable OCR job confirms acceptance when the submission record is empty',async({page})=>{
  const state=await fixture(page,{uploadShape:'expired'});await page.locator('#upload-link').click();
  await page.locator('#ledger-files').setInputFiles(file('synthetic.pdf'));await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');
  await expect(page.locator('#upload-error')).toBeHidden();await expect(page.locator('#ledger-upload-submit')).toBeDisabled();
  await expect(page).toHaveURL(/view=upload$/);expect(state.writes.filter(w=>w.kind==='upload')).toHaveLength(1);
});

for(const uploadShape of ['missing','conflict'])test(`unconfirmed ${uploadShape} record blocks duplicate upload`,async({page})=>{
  const state=await fixture(page,{uploadShape});await page.locator('#upload-link').click();
  await page.locator('#ledger-files').setInputFiles(file('synthetic.pdf'));await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-error')).toContainText('Could not confirm acceptance');
  await expect(page.locator('#ledger-upload-submit')).toBeDisabled();expect(state.writes.filter(w=>w.kind==='upload')).toHaveLength(1);
});
test('pending upload prevents assessment switches and duplicate posts',async({page})=>{
  const state=await fixture(page,{holdUpload:true});await page.locator('#upload-link').click();await page.locator('#ledger-files').setInputFiles(file('paper.pdf'));await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#ledger-upload-submit')).toBeDisabled();await page.locator('[data-exam="e2"]').click();await expect(page.locator('#exam-title')).toHaveText('Work & energy');
  expect(state.writes).toHaveLength(1);state.releaseUpload();await expect(page.locator('#upload-accepted')).toContainText('Student papers processed');
});
test('validation rejection retains selection; uncertain acceptance blocks replay',async({page})=>{
  await fixture(page,{uploadStatus:422});await page.locator('#upload-link').click();await page.locator('#ledger-files').setInputFiles(file('paper.pdf'));await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-error')).toContainText('selection is retained');await expect(page.locator('#ledger-upload-submit')).toBeEnabled();
  await page.locator('#clear-upload').click();await page.unroute('**/api/**');const state=await fixture(page,{uploadStatus:503});await page.locator('#upload-link').click();await page.locator('#ledger-files').setInputFiles(file('paper.pdf'));await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-error')).toContainText('may be queued');await expect(page.locator('#ledger-upload-submit')).toBeDisabled();await expect(page.locator('#clear-upload')).toBeDisabled();expect(state.writes).toHaveLength(1);
});
test('accepted upload with progress outage never becomes an upload-failure retry',async({page})=>{
  const state=await fixture(page,{pollFails:true});await page.locator('#upload-link').click();await page.locator('#ledger-files').setInputFiles(file('paper.pdf'));await page.locator('#ledger-upload-submit').click();
  await expect(page.locator('#upload-accepted')).toContainText('upload was accepted');await expect(page.locator('#ledger-upload-submit')).toBeDisabled();
  await page.getByRole('button',{name:'Reconnect progress',exact:true}).click();expect(state.writes).toHaveLength(1);
});
test('unapproved setup blocks upload and canceled navigation retains files',async({page})=>{
  await fixture(page,{blocked:true});await page.locator('#upload-link').click();await page.locator('#ledger-files').setInputFiles(file('paper.pdf'));
  await expect(page.locator('#ledger-upload-submit')).toBeDisabled();await expect(page.locator('#ledger-readiness')).toContainText('missing');
  await page.locator('[data-exam="e2"]').click();await answerWorkspaceDialog(page,'cancel');await expect(page.locator('#exam-title')).toHaveText('Work & energy');await expect(page.locator('#upload-selection')).toContainText('paper.pdf');
});
test('source defaults save a draft before explicit approval in the new shell',async({page},info)=>{
  const state=await fixture(page);await page.goto('/app/setup.html?exam_id=e&tab=sources');
  await page.getByText('Reference requirements and page ranges',{exact:true}).click();
  await page.getByRole('button',{name:'Add assessment source',exact:true}).click();
  await page.locator('[data-default-version]').selectOption('v');await page.locator('[data-default-pages]').fill('1-2');await page.getByRole('button',{name:'Save assessment source draft',exact:true}).click();
  await expect(page.locator('[data-default-save-state]')).toContainText('not active yet');expect(state.writes.filter(w=>w.kind==='approve')).toHaveLength(0);
  await page.locator('#guide-review-tab').click();await page.locator('#guide-confirm').check();await page.locator('#guide-approve').click();await expect(page.locator('#guide-approval-state')).toContainText('approved');
  expect(state.writes.filter(w=>w.kind==='source')[0].body.bindings[0].page_indices).toEqual([0,1]);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
  await page.evaluate(()=>{document.activeElement?.blur();window.scrollTo(0,0);});await page.screenshot({path:`.impeccable/review/ledger-setup-${info.project.name}.png`,fullPage:true,animations:'disabled'});
  await page.locator('#theme').click();await page.screenshot({path:`.impeccable/review/ledger-setup-dark-${info.project.name}.png`,fullPage:true,animations:'disabled'});
});
test('setup source requests from a previous assessment cannot repopulate the new one',async({page})=>{
  const state=await fixture(page,{holdSources:true});await page.locator('[data-exam="e2"]').click();state.releaseSources();
  await page.goto('/app/setup.html?exam_id=e2&tab=sources');
  await page.getByText('Reference requirements and page ranges',{exact:true}).click();
  await expect(page.locator('#exam-title')).toHaveText('Other assessment');await page.getByRole('button',{name:'Add assessment source',exact:true}).click();await page.locator('[data-default-version]').selectOption('v');await page.locator('[data-default-pages]').fill('1');
  await page.getByRole('button',{name:'Save assessment source draft',exact:true}).click();await expect(page.locator('[data-default-save-state]')).toContainText('saved');expect(state.writes[0].exam).toBe('e2');
});
test('upload task uses the shared light and dark responsive shell',async({page},info)=>{
  await fixture(page);await page.locator('#upload-link').click();await page.locator('#ledger-files').setInputFiles(file('synthetic.pdf'));await expect(page.locator('#ledger-upload-submit')).toBeEnabled();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();await page.evaluate(()=>{document.activeElement?.blur();window.scrollTo(0,0);});
  await page.screenshot({path:`.impeccable/review/ledger-upload-${info.project.name}.png`,fullPage:true,animations:'disabled'});await page.locator('#theme').click();await page.screenshot({path:`.impeccable/review/ledger-upload-dark-${info.project.name}.png`,fullPage:true,animations:'disabled'});
});
