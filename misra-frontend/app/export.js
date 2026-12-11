/* Assessment-scoped exports share the server's readiness and download contracts. */
(function () {
  'use strict';
  const $=id=>document.getElementById(id),esc=value=>MisraUI.escapeHTML(String(value ?? ''));
  let exam=null,epoch=0,sequence=0,busy=false,checking=false,data=null,releases=null;
  const pendingReleases=new Map();
  const blackboard=()=>$('native-export-profile').value==='blackboard';
  const releaseReady=()=>Boolean(releases && data?.rows.length && data.rows.every(r=>!r.issues.some(i=>i.blocking)));
  const releaseStatus=message=>{$('native-release-status').textContent=message;};
  function pendingRelease(examId, record) {
    const key=`misra.pending-grade-release.${examId}`;
    if(record===undefined) {
      const remembered=pendingReleases.get(examId);
      try {
        const saved=sessionStorage.getItem(key);
        if(!saved) return remembered;
        return saved.startsWith('{') ? JSON.parse(saved) : {id:saved, includeMarkedPdfs:false};
      } catch (_) {return remembered;}
    }
    if(record) pendingReleases.set(examId,record);
    else pendingReleases.delete(examId);
    try {if(record) sessionStorage.setItem(key,JSON.stringify(record));else sessionStorage.removeItem(key);} catch (_) {}
  }
  function validRelease(item) {
    return typeof item?.id==='string' && Number.isFinite(Date.parse(item.created_at)) &&
      Number.isInteger(item.paper_count) && item.paper_count>0 &&
      (item.marked_papers===undefined || Array.isArray(item.marked_papers) &&
        item.marked_papers.every(paper=>typeof paper?.paper_id==='string'));
  }
  function renderPapers() {
    const list=$('native-release-paper'), selected=list.value;
    const release=releases?.find(item=>item.id===$('native-release-list').value);
    const options=(release?.marked_papers || []).map(paper=>new Option(
      [paper.student_name, paper.student_number].filter(Boolean).join(' · ') || paper.paper_id, paper.paper_id));
    list.replaceChildren(...options);
    if(options.some(option=>option.value===selected)) list.value=selected;
    $('native-release-pdfs').hidden=!options.length;
  }
  function renderReleases(selected=$('native-release-list').value) {
    const list=$('native-release-list');
    const options=(releases || []).map(item=>new Option(
      `${new Date(item.created_at).toLocaleString()} · ${item.paper_count} ${item.paper_count===1?'paper':'papers'}`,item.id));
    list.replaceChildren(...options);
    if(options.some(option=>option.value===selected)) list.value=selected;
    $('native-release-downloads').hidden=!options.length;
    renderPapers();
  }
  function sync() {
    $('native-export-note').textContent=blackboard() ? 'Blackboard imports Username and one grade column. Student number is used as Username: confirm it matches your Blackboard roster. Incomplete, flagged or unidentified grades are excluded.' : 'Generic CSV is a report of recorded identity, marks, completion and review state. It may include incomplete or flagged records; map its columns to your LMS.';
    $('native-export-csv').disabled=busy || checking || !data || !data.rows.some(r=>!blackboard() || !r.issues.some(i=>i.blocking));
    $('native-export-xlsx').disabled=busy || !exam;
    $('native-export-profile').disabled=busy; $('refresh-export').disabled=busy || checking;
    $('native-release-panel').hidden=!blackboard();
    $('native-release-create').disabled=busy || checking || !releaseReady();
    const pending=exam && pendingRelease(exam.id);
    $('native-release-create').textContent=pending ? 'Retry grade release' : 'Create grade release';
    const include=$('native-release-include-pdfs');
    include.disabled=busy || Boolean(pending);
    if(pending) include.checked=pending.includeMarkedPdfs;
    $('native-release-download').disabled=busy || !$('native-release-list').value;
    $('native-release-pdf').disabled=busy || !$('native-release-paper').value;
    $('native-release-list').disabled=busy;
    $('native-release-paper').disabled=busy;
  }
  function loadExam(value) {
    exam=value;++epoch;++sequence;data=null;releases=null;checking=false;
    $('native-export-checks').innerHTML='';$('native-export-status').textContent='';
    $('native-release-panel').open=false;$('native-release-include-pdfs').checked=true;
    releaseStatus('');renderReleases();sync();
  }
  async function show() {
    if(!exam || busy) return;
    const current=epoch,request=++sequence;data=null;checking=true;sync();$('native-export-status').textContent='Checking recorded marks, review flags and student identity…';
    try {
      const [checks, history]=await Promise.allSettled([
        MisraAPI.gradeExportPreflight(exam.id,'student_number'), MisraAPI.gradeReleases(exam.id),
      ]);
      if(current!==epoch || request!==sequence) return;
      if(history.status==='fulfilled' && Array.isArray(history.value) && history.value.every(validRelease)) {
        releases=history.value;
        if(releases.some(item=>item.id===pendingRelease(exam.id)?.id)) pendingRelease(exam.id,null);
        releaseStatus(releases.length?'':'No saved releases yet.');
      } else {
        releases=null;
        releaseStatus(history.reason?.message || 'Saved releases could not be loaded. Refresh checks to retry.');
      }
      renderReleases();
      if(checks.status==='rejected') throw checks.reason;
      const result=checks.value;
      if(!Array.isArray(result?.rows) || result.rows.some(r=>!Array.isArray(r.issues))) throw new Error('Incomplete export response. Refresh before downloading CSV.');
      data=result;render();$('native-export-status').textContent='Export checks loaded. Working exports use the current recorded marks.';
      if(releases && !releaseReady()) releaseStatus('Resolve all Blackboard blockers before creating a release.');
    } catch(e) {if(current===epoch && request===sequence) {$('native-export-checks').innerHTML=`<p role="alert">${esc(e.message)}</p>`;$('native-export-status').textContent='CSV remains unavailable. Refresh checks or use Excel to inspect the recorded results.';}}
    finally {if(current===epoch && request===sequence) {checking=false;sync();}}
  }
  function render() {
    if(!data) return;
    const included=data.rows.filter(r=>!blackboard() || !r.issues.some(i=>i.blocking));
    $('native-export-checks').innerHTML=`<h3>${included.length} included · ${data.rows.length-included.length} excluded</h3><p>Grade column: <strong>${esc(data.grade_column)}</strong></p>${data.rows.length ? `<div class="export-table-wrap"><table class="paper-table"><thead><tr><th scope="col">Student / Username</th><th scope="col">Recorded mark</th><th scope="col">Included?</th><th scope="col">Next action</th></tr></thead><tbody>${data.rows.map(row=>{const excluded=blackboard() && row.issues.some(i=>i.blocking);return `<tr><td data-label="Student / Username"><strong>${esc(row.student_name || 'Name missing')}</strong><small><br>${esc(row.username || 'Student number missing')}</small></td><td data-label="Recorded mark">${row.score==null ? 'Not recorded' : esc(row.score)} / ${esc(row.max_score)}</td><td data-label="Included?">${excluded ? 'Excluded' : 'Included'}${row.issues.length ? `<p>${row.issues.map(i=>esc(i.message)).join(' · ')}</p>` : ''}</td><td data-label="Next action"><button type="button" data-open-saved-paper="${esc(row.submission_id)}">${row.issues.length ? 'Open paper to resolve' : 'View recorded grade'}</button></td></tr>`;}).join('')}</tbody></table></div>` : '<p>No submissions for this assessment yet.</p>'}`;
  }
  async function createRelease() {
    if(busy || checking || !exam || !releaseReady()) return;
    const examId=exam.id, current=epoch;
    const pending=pendingRelease(examId) || {
      id:crypto.randomUUID(), includeMarkedPdfs:$('native-release-include-pdfs').checked,
    };
    pendingRelease(examId,pending);busy=true;sync();releaseStatus('Saving grade release…');
    try {
      const created=await MisraAPI.createGradeRelease(examId,pending.id,pending.includeMarkedPdfs);
      if(!validRelease(created) || created.id!==pending.id ||
        pending.includeMarkedPdfs && created.marked_papers?.length!==created.paper_count) {
        throw new Error('The release response was incomplete. Retry to check the same release.');
      }
      pendingRelease(examId,null);
      if(current!==epoch) return;
      releases=[created,...releases.filter(item=>item.id!==created.id)];
      renderReleases(created.id);releaseStatus('Grade release saved.');
    } catch(e) {
      if(e.status===409 || e.detail==='Install the marked PDF database upgrade.') pendingRelease(examId,null);
      if(current===epoch) releaseStatus(e.message);
    } finally {busy=false;sync();}
  }
  async function download(kind) {
    const fromRelease=kind==='release' || kind==='pdf';
    const releaseId=fromRelease ? $('native-release-list').value : null;
    const paperId=kind==='pdf' ? $('native-release-paper').value : null;
    if(busy || !exam || kind==='csv' && $('native-export-csv').disabled ||
      fromRelease && !releaseId || kind==='pdf' && !paperId) return;
    busy=true;sync();
    const setStatus=fromRelease ? releaseStatus : message=>{$('native-export-status').textContent=message;};
    setStatus('Preparing download…');
    try {
      let url;
      if(kind==='pdf') url=MisraAPI.gradeReleasePdfUrl(exam.id,releaseId,paperId);
      else if(fromRelease) url=MisraAPI.gradeReleaseCsvUrl(exam.id,releaseId);
      else if(kind==='xlsx') url=MisraAPI.gradeExportXlsxUrl(exam.id);
      else url=MisraAPI.gradeExportCsvUrl(exam.id,$('native-export-profile').value,'student_number');
      const response=await fetch(url,{credentials:'include',cache:'no-store'});
      if(!response.ok) {const body=await response.json().catch(()=>({}));throw new Error(typeof body.detail==='string' ? body.detail : body.detail?.message || `Download failed (${response.status}).`);}
      const blob=await response.blob();if(!blob.size) throw new Error('The downloaded file is empty. Refresh checks before retrying.');
      const header=response.headers.get('content-disposition') || '',name=header.match(/filename="?([^";]+)"?/i)?.[1] || `grades.${kind==='xlsx' || kind==='pdf' ? kind : 'csv'}`;
      const object=URL.createObjectURL(blob),link=document.createElement('a');link.href=object;link.download=name;document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(object),1000);
      const omitted=Number(response.headers.get('x-misra-omitted-rows') || 0);setStatus(`File downloaded.${omitted ? ` ${omitted} rows withheld. Review exclusions before LMS import.` : ''}`);
    } catch(e) {setStatus(e.message);window.showToast(e.message,'error');}
    finally {busy=false;sync();}
  }
  $('native-export-profile').addEventListener('change',()=>{render();sync();});$('refresh-export').addEventListener('click',show);
  $('native-export-csv').addEventListener('click',()=>download('csv'));$('native-export-xlsx').addEventListener('click',()=>download('xlsx'));
  $('native-release-create').addEventListener('click',createRelease);
  $('native-release-download').addEventListener('click',()=>download('release'));
  $('native-release-list').addEventListener('change',()=>{renderPapers();sync();});
  $('native-release-pdf').addEventListener('click',()=>download('pdf'));
  window.MisraLedgerExport={loadExam,show,isBusy:()=>busy};
})();
