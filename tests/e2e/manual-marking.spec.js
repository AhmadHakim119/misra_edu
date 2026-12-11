const { test, expect } = require('@playwright/test');
const { resolve } = require('node:path');
const { staticWorkspace } = require('./fixtures/static-workspace');
const { answerWorkspaceDialog } = require('./fixtures/workspace-dialog');

async function fixture(page) {
  await staticWorkspace(page);
  const writes = [];
  const saved = new Map();
  let reject = true;
  const criteria = [
    { id:'result', title:'Acceleration halves', description:'States the new acceleration.', points:2, scoring_type:'binary' },
    { id:'reason', title:'Inverse relationship', description:'Explains the inverse relationship with mass at constant force.', points:1, scoring_type:'binary' },
  ];
  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace('/api','');
    if (path === '/auth/me') return route.fulfill({json:{id:'teacher',role:'teacher'}});
    if (path === '/exams') return route.fulfill({json:[{id:'exam',title:'Synthetic MECH 101'}]});
    if (path === '/submissions') return route.fulfill({json:[]});
    if (path === '/jobs') return route.fulfill({json:{items:[]}});
    if (path === '/exams/exam/manual-marking') return route.fulfill({json:{
      questions:[{id:'q3',number:'3'},{id:'q4',number:'4'}],
      papers:[{id:'p1',number:'00123',name:'Sample Student 01'},{id:'p2',number:'00124',name:'Sample Student 02'}],
    }});
    if (path.startsWith('/exams/exam/manual-marking/')) {
      const [, , , , question, , paper] = path.split('/');
      const id = `${question}/${paper}`;
      if (request.method() === 'PUT') {
        writes.push({question,paper,...request.postDataJSON()});
        if (reject) { reject = false; return route.fulfill({status:409,json:{detail:'Reload the changed rubric.'}}); }
        const {marks, notes} = request.postDataJSON();
        saved.set(id,{marks,notes,score:Object.values(marks).reduce((sum,value)=>sum+Number(value),0)});
      }
      const mark = saved.get(id);
      return route.fulfill({json:{question_id:question,submission_id:paper,question_text:'Explain acceleration when mass doubles at the same force.',
        reference_text:'Acceleration is inversely proportional to mass.',rubric:{max_score:3,scoring_contract:'exact',criteria},
        pages:[{index:1,box:{x:.1,y:.33,width:.8,height:.24},origin:'template'}], blocker:null,
        recorded_score:mark?.score ?? null, manual_mark:mark ?? null, token:'a'.repeat(64)}});
    }
    if (/^\/submissions\/p\d\/pages\/1$/.test(path)) {
      if (process.env.MISRA_MANUAL_PAGE_FIXTURES) {
        const paperId = path.split('/')[2];
        return route.fulfill({path:resolve(process.env.MISRA_MANUAL_PAGE_FIXTURES, `${paperId}.png`),contentType:'image/png'});
      }
      return route.fulfill({contentType:'image/svg+xml',body:`<svg xmlns="http://www.w3.org/2000/svg" width="560" height="720"><rect width="560" height="720" fill="#fffdf8"/><g fill="#18263a" font-family="sans-serif"><text x="42" y="70" font-size="21">MECH 101 · Synthetic paper</text><text x="42" y="180" font-size="18">3. Force stays constant as mass doubles.</text><text x="64" y="294" font-size="20" font-style="italic">Acceleration becomes half.</text></g></svg>`});
    }
    return route.fulfill({json:{}});
  });
  return writes;
}

test('manual marking keeps the question while saving and advancing through original papers', async ({page}, info) => {
  const writes = await fixture(page);
  await page.goto('/app/grading.html?exam_id=exam');
  await page.getByRole('link',{name:'Mark by question'}).click();
  await expect(page.getByRole('heading',{name:'Mark by question'})).toBeVisible();
  await expect(page.getByRole('img',{name:'Original submitted page 2'})).toBeVisible();
  await expect(page.getByRole('heading',{name:'Approved rubric'})).toBeVisible();
  await page.getByLabel('Acceleration halves').selectOption('2');
  await page.getByLabel('Inverse relationship').selectOption('0');
  await page.getByLabel('Instructor note (optional)').fill('The inverse relationship is missing.');
  const save = page.getByRole('button',{name:'Save & next paper'});
  await save.click();
  await expect(page.getByRole('alert')).toContainText('Reload the changed rubric');
  await expect(page.getByLabel('Inverse relationship')).toHaveValue('0');
  await expect(page.getByLabel('Student paper')).toHaveValue('p1');
  await page.getByRole('button',{name:'Next paper',exact:true}).click();
  await answerWorkspaceDialog(page,'cancel');
  await expect(page.getByLabel('Student paper')).toHaveValue('p1');
  await page.evaluate(()=>window.scrollTo(0,0));
  await page.screenshot({path:info.outputPath('manual-light.png'),fullPage:true});
  await page.getByLabel('Instructor note (optional)').press('Control+Enter');
  await expect(page.getByLabel('Student paper')).toHaveValue('p2');
  await expect(page.getByLabel('Question',{exact:true})).toHaveValue('q3');
  expect(writes.map(({question,paper,marks})=>[question,paper,marks])).toEqual([
    ['q3','p1',{result:'2',reason:'0'}],['q3','p1',{result:'2',reason:'0'}],
  ]);
  await page.getByRole('button',{name:'Previous paper',exact:true}).click();
  await expect(page.getByLabel('Acceleration halves')).toHaveValue('2');
  await expect(page.getByLabel('Inverse relationship')).toHaveValue('0');
  await page.evaluate(()=>MisraTheme.set('dark'));
  await page.evaluate(()=>window.scrollTo(0,0));
  await page.screenshot({path:info.outputPath('manual-dark.png'),fullPage:true});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
});
