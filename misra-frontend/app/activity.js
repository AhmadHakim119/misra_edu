(function () {
  'use strict';
  const scope=MisraWorkspace.page;
  const {$,esc,link,params,ready}=MisraApp;
  const host=$('activity-host'), error=$('activity-error');
  const jobStatus=MisraJobStatus;
  const winding=new Set(['pausing','stopping','cancelling']);
  const STUCK_MS=5*60*1000;
  let rows=[], request=0, timer, pending=false;
  const queued=new Set();   // job ids whose action is inside the undo window (nothing sent yet)

  function age(job){
    const stamp=Date.parse(job.updated_at||job.created_at||'');
    if(!Number.isFinite(stamp))return null;
    return Math.max(0,Date.now()-stamp);
  }
  function ago(ms){
    const m=Math.round(ms/60000);
    return m<1?'less than a minute ago':m<60?`${m} min ago`:`${Math.round(m/60)} h ago`;
  }
  function windingNote(job){
    const ms=age(job);
    if(!winding.has(job.status)||ms==null)return '';
    const stuck=ms>=STUCK_MS;
    return `<p class="job-age${stuck?' job-age-stuck':''}" role="${stuck?'note':'presentation'}">Last update ${esc(ago(ms))}.${stuck?' Still waiting for a safe checkpoint. Your saved work is kept. If you restarted the worker, ask an administrator to check background processing. Do not start the same work again.':''}</p>`;
  }

  function render() {
    const activePapers=new Set(rows.filter(job=>job.job_type==='grade_submission' && jobStatus.isActive(job))
      .map(job=>job.submission_id));
    const seenPapers=new Set();
    host.innerHTML=rows.map(job=>{
      const active=jobStatus.isActive(job), grading=job.job_type==='grade_submission';
      const gradingActive=grading && activePapers.has(job.submission_id);
      const older=grading && seenPapers.has(job.submission_id);
      if(grading)seenPapers.add(job.submission_id);
      const hold=queued.has(job.id)?'disabled':'';
      const canRetry=['failed','stopped'].includes(job.status) && !gradingActive && !older && !jobStatus.needsVision(job);
      const paper=job.submission_id ? `<a class="button" href="${link(job.job_type.startsWith('ocr')?'extraction':'grading',{exam_id:job.exam_id,submission_id:job.submission_id})}">Open paper</a>` : '';
      const controls=job.status==='paused'?`<button type="button" data-activity-action="resume" data-job-id="${esc(job.id)}" ${hold}>Resume</button><button type="button" data-activity-action="cancel" data-job-id="${esc(job.id)}" ${hold}>Cancel activity</button>`
        :['queued','processing','retrying'].includes(job.status)?`<button type="button" data-activity-action="pause" data-job-id="${esc(job.id)}" ${hold}>Pause</button><button type="button" data-activity-action="cancel" data-job-id="${esc(job.id)}" ${hold}>Cancel activity</button>`
        :job.status==='pausing'?`<button type="button" data-activity-action="resume" data-job-id="${esc(job.id)}" ${hold}>Keep running</button>`:'';
      const action=grading && active && !winding.has(job.status)
        ? `<button class="stop-grading" data-stop-job="${esc(job.id)}" type="button" ${hold}>Stop grading</button>`
        : canRetry ? `<button data-retry-job="${esc(job.id)}" type="button">${job.status==='stopped'?'Resume grading':'Retry safely'}</button>` : '';
      const wait=queued.has(job.id)?'<p class="job-age" role="note">Not sent yet. Use Undo in the notice at the bottom of the screen to keep this running.</p>':'';
      return `<article class="record-row"><div class="activity-job"><h3><span data-i18n>${esc(jobStatus.task(job))}</span> · <span data-i18n>${esc(jobStatus.title(job))}</span></h3><p data-i18n>${esc(jobStatus.message(job))}</p>${windingNote(job)}${wait}${jobStatus.details(job,esc)}${active?jobStatus.progress(job):''}</div><div class="inline-actions">${paper}${controls}${controls?'':action}</div></article>`;
    }).join('')||'<p data-i18n>No recent processing jobs.</p>';
  }

  function schedule() {
    scope.cancelTimer(timer);
    if(rows.some(jobStatus.isActive))timer=scope.later(load,5000);
  }

  async function load() {
    if(pending)return;
    const current=++request;
    try {
      const data=await MisraAPI.workspaceJobs(20);
      if(current!==request || scope.signal.aborted)return;
      if(!Array.isArray(data?.items))throw Error('Job response incomplete.');
      rows=data.items.filter(job=>!params.get('exam_id') || job.exam_id===params.get('exam_id'));
      render();error.textContent='';
    } catch(e) {
      if(current===request && !scope.signal.aborted)error.textContent=e.message+' Jobs may still be running; refresh to reconnect.';
    } finally { if(current===request)schedule(); }
  }

  async function send(id,kind){
    if(scope.signal.aborted)return;
    pending=true;++request;scope.cancelTimer(timer);error.textContent='';
    try {
      const updated=await (kind==='stop'?MisraAPI.stopJob(id):kind==='retry'?MisraAPI.retryJob(id):MisraAPI.controlActivity(id,kind));
      if(scope.signal.aborted)return;
      if(updated?.id!==id)throw Error('The job action could not be confirmed. Refresh Activity.');
      const previous=rows.find(job=>job.id===id);
      rows=previous ? [{...previous,...updated}, ...rows.filter(job=>job.id!==id)] : rows;
    } catch(e) {
      if(!scope.signal.aborted)error.textContent=kind==='resume'&&rows.find(job=>job.id===id)?.status==='pausing'
        ?'The pause could not be undone because it is already being applied. It will finish at the next safe checkpoint, then you can resume.':e.message;
    } finally {
      pending=false;render();schedule();
    }
  }

  const wording={stop:'Stopping grading',pause:'Pausing',cancel:'Cancelling this activity'};
  function queue(id,kind){
    if(queued.has(id))return;
    queued.add(id);render();
    MisraUndo.defer({
      key:`job:${id}`,
      message:`${wording[kind]} in a few seconds. Saved grades and files are kept.`,
      run:()=>{queued.delete(id);return send(id,kind);},
      onUndo:()=>{queued.delete(id);render();schedule();},
      onSettled:()=>{}
    });
  }

  host.addEventListener('click',event=>{
    const button=event.target.closest('[data-stop-job],[data-retry-job],[data-activity-action]');
    if(!button || pending)return;
    const id=button.dataset.jobId||button.dataset.stopJob||button.dataset.retryJob;
    const action=button.dataset.activityAction;
    if(button.dataset.stopJob)return queue(id,'stop');
    if(action==='pause'||action==='cancel')return queue(id,action);
    // Resume, keep running and retry do not discard anything, so they run straight away.
    button.disabled=true;
    send(id,button.dataset.retryJob?'retry':action).then(()=>host.querySelector('a.button')?.focus({preventScroll:true}));
  });
  scope.guard(()=>pending||MisraUndo.hasPending(),()=>false);
  $('activity-refresh').addEventListener('click',load);
  ready.then(load).catch(e=>error.textContent=e.message);
})();
