const assert = require('node:assert/strict');
const S = require('../../misra-frontend/app/review-summary.js');
const crit = ['Trade-off 1 explanation','Trade-off 1 example','Trade-off 2 explanation','Trade-off 2 example','Multi-tenant pros','Multi-tenant cons','Multi-instance cons','Justified recommendation'];
const defs = crit.map((t,i)=>({id:'c'+i,title:t}));
const items = [];
const GEN='A saved check raised this concern.', ACT='Check the stated issue against this criterion, the student work and the approved policy.';
items.push({title:'Verification requested review',reason:'The verification stage recorded a concern.',action:'Inspect the criterion-specific verification explanation.'});
items.push({title:'Unclear student work',reason:GEN,action:ACT});
items.push({title:'Missing result credit',reason:GEN,action:ACT});
items.push({title:'Agent interpretation conflict',reason:GEN,action:ACT});
items.push({title:'Criterion evidence needs checking',reason:'At least one criterion has uncertain or incomplete supporting evidence.',action:'Inspect the criterion feedback.'});
[0,1,2,3,4,5,6].forEach(i=>items.push({title:'Unclear student work',criterion_id:'c'+i,reason:'Check unclear signs, digits or cancelled work on the original page.',action:ACT}));
items.push({title:'Missing result credit',criterion_id:'c7',reason:'A result mark was awarded although the AI says the required result is missing.',action:ACT});
defs.forEach((d,i)=>items.push({title:'Agent interpretation conflict',criterion_id:d.id,reason:'The assessor and verifier interpret the method, visible work, error or marking policy differently.',action:ACT}));
const caveats=['However, the evidence is OCR-derived and untrusted; the visible student response must be confirmed before awarding credit.','However, this relies on untrusted OCR evidence; the visible student response must be confirmed before awarding credit.'];
const vcrit = defs.map((d,i)=>({criterion_id:d.id, explanation: i<7
  ? `The student text lists item ${i} which appears to satisfy the criterion. ${caveats[i%2]} Review check: Check unclear signs, digits or cancelled work on the original page. Review check: The assessor and verifier interpret the method differently.`
  : 'The student text does not visibly include a recommendation or justification in the provided OCR segments. The criterion cannot be confirmed as met. Review check: A result mark was awarded although the AI says the required result is missing.'}));
defs.forEach((d,i)=>items.push({title:'Verification requested review',criterion_id:d.id,reason:vcrit[i].explanation,action:'Inspect the criterion-specific verification explanation.'}));
const answer = {score:4,needs_review:true,criteria_scores:defs.map(d=>({criterion_id:d.id})),review_explanation:{items},
  grading_raw_response:{grading_package:{rubric:{criteria:defs}},verification:{status:'needs_review',summary:'All eight criteria appear potentially met.',criteria:vcrit}}};

const s = S.summarize(answer);
assert.equal(s.total, 8);
assert.equal(s.priority.length, 1, 'only the real finding is priority');
assert.equal(s.flagged, 1, 'one criterion, counted once');
assert.equal(s.specific.length, 0, 'verifier-covered criterion is not listed twice');
assert.equal(s.priority[0].label, 'Justified recommendation');
assert.match(s.priority[0].text, /does not visibly include a recommendation/);
assert.equal(s.common.length, 1, 'the repeated OCR caveat is stated once');
assert.match(s.common[0].text, /untrusted/);
assert.equal(s.broad.some(g=>g.title==='Agent interpretation conflict' && g.count===8), true);
assert.equal(s.broad.some(g=>g.title==='Unclear student work'), true);
const html = S.render(answer);
const before = items.map(i=>`${i.title} ${i.reason} ${i.action}`).join(' ').length + vcrit.map(v=>v.explanation).join(' ').length*2;
console.log('rendered chars', html.length, 'vs repeated raw chars ~', before);
assert.ok(html.length < before/2, 'summary is less than half the raw text');
assert.equal((html.match(/untrusted/gi)||[]).length <= 2, true, 'caveat not repeated per criterion');
assert.equal((html.match(/Justified recommendation/g)||[]).length, 1);
assert.doesNotMatch(html, /Verification requested review/);
// HTML escaping of untrusted student/verifier text
const evil = S.render({needs_review:true,criteria_scores:[{criterion_id:'x'}],review_explanation:{items:[{title:'<img src=x onerror=1>',criterion_id:'x',reason:'<script>1</script>'}]}});
assert.doesNotMatch(evil, /<img|<script/);
// no issues
assert.match(S.render({needs_review:false,review_explanation:{items:[]}}), /No recorded issue/);
console.log('review-summary tests passed');
