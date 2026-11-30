const assert = require('node:assert/strict');
const C = require('../../misra-frontend/app/consistency-checks.js');
const q = (id,n,text,extra={}) => ({question_id:id,question_number:n,question_text:text,max_score:4,...extra});

// --- duplicate question copies and text bleeding between questions
const Q2 = 'Architectural decisions involve trade-offs between non-functional quality attributes. Explain TWO such trade-offs and give a real product example for each of them.';
let r = C.checkQuestions([q('a','2',Q2), q('b','3',Q2), q('c','4','Compare multi-tenant and multi-instance database organisation for a SaaS medical product.')]);
assert.ok(r.issues.some(i=>i.code==='duplicate' && i.ids.join()==='a,b'), 'identical copies flagged');
r = C.checkQuestions([q('a','2','Explain two trade-offs between quality attributes and give an example. 3. Compare multi-tenant and multi-instance database organisation for a SaaS product.'), q('c','3','Compare multi-tenant and multi-instance database organisation for a SaaS product.')]);
assert.ok(r.issues.some(i=>i.code==='bleed-marker' && i.ids[0]==='a'), 'part of Q3 inside Q2 flagged');
assert.ok(r.issues.some(i=>i.code==='bleed-text'), 'opening of Q3 inside Q2 flagged');
r = C.checkQuestions([q('a','1','Define polymorphism and give one example in a language you know well.'), q('b','2','Describe the difference between a process and a thread in an operating system.')]);
assert.equal(r.issues.length, 0, 'clean questions produce no findings');
r = C.checkQuestions([q('a','2',Q2), q('b','2','A completely different prompt about normalisation of relational schemas to third normal form.')]);
assert.ok(r.issues.some(i=>i.code==='same-number'));

// numbered sub-list inside one question must not look like a pasted question
r = C.checkQuestions([q('a','2','Answer all parts of this question. 1. Define coupling in software design. 2. Define cohesion in software design. 3. Explain why low coupling is desirable.'), q('b','3','Compare multi-tenant and multi-instance database organisation for a SaaS medical product.')]);
assert.equal(r.issues.filter(i=>i.code==='bleed-marker').length, 0, 'sub-list is not a bleed');

// --- extraction mapping (user example: Q3's page-5 text mapped to Q1, which also has page 1)
const src = (id,page,text) => ({id,page_index:page,extracted_text:text});
const row = (id,n,text,sources) => ({question:{id,question_number:n,question_text:text},sources});
const Qs = {
  1:'Explain security versus usability with a banking application example.',
  2:'Describe maintainability versus performance using caching in a streaming service.',
  3:'Compare multi-tenant and multi-instance database organisation and recommend one for private medical clinics.'
};
let report = {questions:[
  row('q1','1',Qs[1],[src('s1',0,'Security vs usability: two factor login is safer but slower, for example banking apps'), src('s5',4,'Multi-tenant has low cost, multi-instance gives isolation, I recommend multi-instance for medical clinics')]),
  row('q2','2',Qs[2],[src('s2',1,'Maintainability vs performance: caching improves speed but adds complexity, for example Netflix')]),
  row('q3','3',Qs[3],[])]};
let flags = C.checkExtraction(report);
assert.ok(flags.has('s5'), 'page-5 text mapped to Q1 is flagged');
assert.ok(!flags.has('s1') && !flags.has('s2'), 'correct fragments are not flagged');
const s5 = flags.get('s5'); assert.ok(s5.some(f=>f.code==='order-after'), 'order rule fires');
assert.ok(s5.some(f=>f.code==='content' && f.target==='q3'), 'content rule suggests Q3');
// label rule
report = {questions:[row('q1','1',Qs[1],[src('a',0,'3) Multi-tenant is cheaper and I recommend it')]), row('q3','3',Qs[3],[])]};
assert.ok(C.checkExtraction(report).get('a').some(f=>f.code==='label' && f.target==='q3'));
// clean paper: no false positives, including a question that spans two pages
report = {questions:[
  row('q1','1',Qs[1],[src('a',0,'Security versus usability, banking application one time passwords slow the user down')]),
  row('q2','2',Qs[2],[src('b',1,'Maintainability versus performance caching streaming complexity'), src('b2',2,'more about caching and streaming service complexity')]),
  row('q3','3',Qs[3],[src('c',2,'Multi-tenant versus multi-instance database for private medical clinics')])]};
assert.equal(C.checkExtraction(report).size, 0, 'no false positive on an ordered paper');
// same text under two questions
const same = 'The same extracted paragraph copied twice into two different answers here.';
report = {questions:[row('q1','1',Qs[1],[src('a',0,same)]), row('q2','2',Qs[2],[src('b',1,same)])]};
assert.equal(C.checkExtraction(report).size, 2);

// --- rubric quality
const key = 'Security versus usability: more authentication layers such as two factor codes make login slower and more frustrating, for example a banking application asking a one time password for every transfer.';
const bad = q('q1','1',Qs[1],{max_score:4, answer_key:{reference_text:key}, criteria:[
  {id:'a',title:'Good answer',description:'The student gives a good clear answer',max_points:2},
  {id:'b',title:'Correct explanation',description:'Correct explanation of the idea',max_points:2},
  {id:'c',title:'Extra',description:'Correct explanation of the idea',max_points:1}]});
let ri = C.checkRubric(bad,[bad]).map(i=>i.code);
for (const code of ['points','vague','duplicate-criteria','coverage']) assert.ok(ri.includes(code), 'rubric: '+code+' got '+ri);
const good = q('q1','1',Qs[1],{max_score:2, answer_key:{reference_text:key}, criteria:[
  {id:'a',title:'Names the trade-off',description:'Identifies that stronger authentication layers such as two factor codes reduce usability by slowing login',max_points:1},
  {id:'b',title:'Real example',description:'Gives a banking application that asks a one time password for every transfer',max_points:1}]});
assert.equal(C.checkRubric(good,[good]).length, 0, 'a specific rubric is left alone: '+JSON.stringify(C.checkRubric(good,[good])));
// criteria attached to the wrong question
const other = q('q3','3',Qs[3],{max_score:2, criteria:[{id:'x',title:'Tenant',description:'Compares multi-tenant against multi-instance database organisation for private medical clinics',max_points:2}]});
const wrong = q('q1','1',Qs[1],{max_score:2, criteria:[{id:'x',title:'Tenant',description:'Compares multi-tenant against multi-instance database organisation for private medical clinics',max_points:2}]});
assert.ok(C.checkRubric(wrong,[wrong,other]).some(i=>i.code==='other-question'));
// panel is escaped
const html = C.renderGuidePanel([q('x','1','<img src=x onerror=1> duplicated prompt about something long enough here'), q('y','1','<img src=x onerror=1> duplicated prompt about something long enough here')], id=>'setup.html?q='+id);
assert.doesNotMatch(html, /<img/);
console.log('consistency-checks tests passed');
