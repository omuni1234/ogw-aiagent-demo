import {icon,esc,enc,api,jsonPost,title,refresh,number} from './ui.js';
import {dashboard,chat,jobs,jobTable,histories,detail,eventList,settings} from './views.js';

import {sequence,selectEvent,filteredEvents} from './sequence.js';
import {profileView,readProfileForm,profileBody} from './profiles.js';
import {newTrends,trends,clickTrend,changeTrend} from './trends.js';
import {previewFile,startFile} from './manifests.js';

const $=selector=>document.querySelector(selector);
const main=$('#main');
const names={dashboard:'検証ダッシュボード',chat:'対話デモ',profiles:'実験プロファイル',jobs:'CSV一括検証',trends:'傾向分析',runs:'実行履歴・電文',run:'実行詳細',settings:'環境情報'};
const newDraft=()=>({prompt:'',phase:'search',expected:['get_location'],path:''});
function readChat(){try{return localStorage.getItem('gateway-poc.chat')||''}catch{return ''}}
function setChat(id){
  state.chatId=id;
  try{if(id)localStorage.setItem('gateway-poc.chat',id);else localStorage.removeItem('gateway-poc.chat')}catch{/* Current tab still works without storage. */}
}
const state={
  reportProvider:'bedrock',source:'',onlyExtra:false,page:0,file:null,uploadBusy:false,chatBusy:false,chatError:'',
  chatId:readChat(),config:{provider:'fixture',model:'',profile_id:'',description:'standard',scopes:['location','kyc']},draft:newDraft(),
  eventTurn:'',eventLayer:'',eventCall:'',seqTurn:'',seqView:'business',seqCall:'',seqId:'',
  trends:newTrends(),manifest:'',preview:null,previewToken:0,
  profileBase:'',profileDraft:null,profileBusy:false,route:null,data:null
};
let epoch=0, noticeTimer;
for(const node of document.querySelectorAll('[data-icon]')) node.innerHTML=icon(node.dataset.icon);
function notify(message){
  const target=$('#notice');
  target.textContent=message;target.hidden=false;
  clearTimeout(noticeTimer);noticeTimer=setTimeout(()=>{target.hidden=true},5000);
}
function errorHtml(error){return `<div class="error" role="alert">${esc(error.message||error)}</div>`}
function currentRoute(){
  const parts=location.hash.slice(1).split('/');
  const view=Object.hasOwn(names,parts[0])?parts[0]:'dashboard';
  const seed=view==='trends'&&parts[2]==='sample'?parts[3]:null;
  return {view,id:parts[1]||'',key:view+'/'+(parts[1]||''),seed};
}
function draw(){
  const {view,id}=state.route,d=state.data;
  const views={
    dashboard:()=>dashboard(d,state),settings:()=>settings(d),profiles:()=>profileView(d,state),jobs:()=>jobs(d,state),
    runs:()=>histories(d,state,id),run:()=>detail(d,state),chat:()=>chat(d,state),
    trends:()=>trends(d,state.trends)
  };
  main.innerHTML=views[view]();
  if(view==='jobs')void previewFile(state);
  if(view==='chat'){
    const log=$('#chat-log'); log.scrollTop=log.scrollHeight;
    const form=$('#chat-form');
    if(state.chatBusy||d.run&&['failed','running'].includes(d.run.status)){
      form.querySelectorAll('input,textarea,select,button').forEach(el=>{el.disabled=true});
      if(!state.chatBusy){
        $('#chat-error').innerHTML=d.run.status==='failed'?
          errorHtml(d.run.error||'この対話は失敗しました。「新しい対話」から開始してください。'):
          '<p class="pending">ターンを実行中です。完了すると自動で表示します。</p>';
      }
    }
  }
}
async function fetchRoute({view,id,seed}){
  if(view==='dashboard'){
    const [s,r]=await Promise.all([api('/api/summary'),api('/api/runs?limit=6')]);
    return {groups:s.groups,breakdown:s.breakdown,runs:r.runs};
  }
  if(view==='profiles')return api('/api/profiles');
  if(view==='settings'){
    const [s,h]=await Promise.all([api('/api/settings'),api('/api/health')]);return {settings:s,health:h};
  }
  if(view==='jobs'){
    const [list, catalog]=await Promise.all([api('/api/jobs'),
      api('/api/manifests').then(manifests=>({manifests})).catch(err=>({manifestError:err.message}))]);
    return {...list,...catalog};
  }
  if(view==='trends'){
    const {jobs}=await api('/api/jobs');
    const target=id||jobs[0]?.id;
    if(!target)return {jobs,job:null,records:[]};
    const query=seed==null?'':'?seed='+enc(seed);
    const result=await api('/api/jobs/'+enc(target)+'/trends'+query);
    return {jobs,...result,sampled:seed!=null && !!result.sample};
  }
  if(view==='runs'){
    const params=new URLSearchParams({limit:'101',offset:String(state.page*100)});
    if(id)params.set('job_id',id);
    const result=await api('/api/runs?'+params);
    return {runs:result.runs.slice(0,100),hasNext:result.runs.length>100};
  }
  if(view==='run')return api('/api/runs/'+enc(id));
  const chatId=state.chatId;
  const result=chatId?api('/api/runs/'+enc(chatId)).catch(err=>{
    if(err.status!==404) throw err;
    if(state.chatId===chatId)setChat('');
    return {run:null,turns:[]};
  }):Promise.resolve({run:null,turns:[]});
  const [s,r,p]=await Promise.all([api('/api/settings'),result,api('/api/profiles')]);
  return {settings:s,profiles:p.profiles,...r};
}
function menu(open){
  $('#sidebar').classList.toggle('open',open);$('#scrim').hidden=!open;
  $('#sidebar').inert=!open&&window.matchMedia('(max-width: 850px)').matches;
  $('#menu-toggle').setAttribute('aria-expanded',String(open));
}
async function route(){
  const next=currentRoute(),navChange=next.key!==state.route?.key;
  if(navChange){
    state.eventTurn='';state.eventLayer='';state.eventCall='';state.seqTurn='';state.seqView='business';state.seqCall='';state.seqId='';state.page=0;state.source='';state.onlyExtra=false;
    state.data=null;menu(false);
    main.innerHTML='<div class="loading" role="status">読み込み中…</div>';
    window.scrollTo(0,0);
  }
  const key=++epoch;
  state.route=next;
  document.title=names[next.view]+' | Open Gateway PoC';
  document.querySelectorAll('.sidebar nav a').forEach(link=>{
    const active=link.getAttribute('href')==='#'+(next.view==='run'?'runs':next.view);
    if(active)link.setAttribute('aria-current','page');else link.removeAttribute('aria-current');
  });
  main.setAttribute('aria-busy','true');
  try{
    const data=await fetchRoute(next);
    if(key!==epoch)return;
    state.data=data;draw();
  }catch(error){
    if(key===epoch){state.data=null;main.innerHTML=`${title(names[next.view])}${errorHtml(error)}<div class="spacer">${refresh()}</div>`}
  }finally{if(key===epoch)main.setAttribute('aria-busy','false')}
}
async function updateHealth(){
  const el=$('#health');
  try{
    const h=await api('/api/health'), good=Object.values(h).every(v=>v==='ok');
    el.className='health '+(good?'good':'bad');
    el.innerHTML='<i></i>'+(good?'ローカルサービス正常':'サービスの応答を確認');
  }catch{
    el.className='health bad';el.innerHTML='<i></i>管理APIに接続できません';
  }
}
function checkedValues(name){return Array.from(document.querySelectorAll(`input[name="${name}"]:checked`),el=>el.value)}
function syncChatInputs(){
  if(!$('#chat-form'))return;
  state.draft={prompt:$('#prompt').value,phase:$('#chat-phase').value,expected:checkedValues('expected'),path:$('#expected-path').value};
  if(!state.chatId)state.config={provider:$('#chat-provider').value,model:$('#chat-model').value,
    description:$('#chat-desc').value,profile_id:$('#chat-profile').value,scopes:checkedValues('scope')};
}
function changeFile(file){
  state.file=file||null;
  if(!$('#job-form'))return;
  $('#file-label').textContent=state.file?.name||'検証CSVを選択、またはここにドロップ';
  $('#job-form button[type=submit]').disabled=!state.file||state.uploadBusy;
  $('#job-error').replaceChildren();
}
async function sendTurn(){
  if(state.chatBusy)return;
  syncChatInputs();
  const draft={...state.draft},config={...state.config};
  if(!draft.prompt.trim()){ $('#prompt').focus();return }
  if(!state.chatId&&config.provider==='bedrock'&&!config.model.trim()&&!state.data.settings.default_model){
    $('#chat-error').innerHTML=errorHtml('BedrockのモデルIDを入力してください。');$('#chat-model').focus();return;
  }
  state.chatBusy=true;state.chatError='';draw();
  let submitted=false;
  try{
    if(!state.chatId){
      const created=await api('/api/chats',jsonPost({...config,model:config.provider==='fixture'?'fixture':config.model.trim(),temperature:0}));
      setChat(created.id);
    }
    const result=await api('/api/chats/'+enc(state.chatId)+'/turns',jsonPost({
      prompt:draft.prompt,phase:draft.phase,expected_tools:draft.expected,expected_state_path:draft.path.trim()?draft.path.trim().split('|').map(s=>s.trim()):[]
    }));
    submitted=true;
    if(result.status==='failed')state.chatError=result.error||'ターンの実行に失敗しました。';
    state.draft={...draft,prompt:'',path:''};
  }catch(err){state.chatError=err.message}
  finally{
    state.chatBusy=false;
    if(state.route.view==='chat')await route();
    else notify(state.chatError|| (submitted?'対話ターンが完了しました。':'対話を更新しました。'));
  }
}
async function saveProfile(){
  if(state.profileBusy)return;
  const form=$('#profile-form');
  state.profileDraft=readProfileForm(form);
  let body;
  try {body=profileBody(state.profileDraft)} catch(err){$('#profile-error').innerHTML=errorHtml(err);return}
  state.profileBusy=true;
  form.querySelector('fieldset').disabled=true;
  $('#profile-error').replaceChildren();
  try {
    const saved=await api('/api/profiles',jsonPost(body));
    state.profileBase=saved.id;state.profileDraft=saved;state.profileBusy=false;
    if(state.route.view==='profiles')await route();
    notify('プロファイルを保存しました。ID '+saved.id);
  }catch(err){
    if($('#profile-error'))$('#profile-error').innerHTML=errorHtml(err);
    else notify(err.message);
  }finally{
    state.profileBusy=false;
    if($('#profile-form'))$('#profile-form').querySelector('fieldset').disabled=false;
  }
}
function showWire(id){
  const row=[...document.querySelectorAll('button[data-wire]')].find(el=>el.dataset.wire===id);
  if(!row)return;
  state.seqId=id;
  document.querySelectorAll('button[data-wire][aria-pressed=true]').forEach(el=>el.setAttribute('aria-pressed','false'));
  row.setAttribute('aria-pressed','true');
  $('#wire-payload').innerHTML=selectEvent(state.data,state);
}
async function submitJob(server=false){
  if(state.uploadBusy || (server?!state.preview:!state.file))return;
  state.uploadBusy=true;
  const errorId=server?'#manifest-error':'#job-error';
  const lockControls=()=>document.querySelectorAll('#job-form button[type=submit],#manifest-form button,#manifest-form select');
  lockControls().forEach(el=>{el.disabled=true});
  $(errorId).replaceChildren();
  try{
    let result;
    if(server){
      result=await startFile(state.preview);
      state.manifest='';
      state.preview=null;
    }else{
      const form=new FormData();
      form.append('file',state.file,state.file.name);
      result=await api('/api/jobs',{method:'POST',body:form});
      state.file=null;
    }
    notify(number(result.total)+' 件の実行を登録しました。');
    if(state.route.view==='jobs')await route();
  }catch(error){
    if($(errorId))$(errorId).innerHTML=errorHtml(error);else notify(error.message);
  }finally{
    state.uploadBusy=false;
    lockControls().forEach(el=>{el.disabled=false});
    if($('#manifest-form'))$('#manifest-form button[type=submit]').disabled=!state.preview;
    if($('#job-form')) {
      const submit=$('#job-form button[type=submit]');submit.disabled=!state.file;
      submit.innerHTML=icon('play')+'一括検証を開始';
    }
  }
}
async function stopJob(button){
  const id=button.dataset.id;
  if(!window.confirm(`このジョブで待機中の最大 ${button.dataset.count} 件を停止しますか？ 実行中のケースは最後まで処理されます。`))return;
  button.disabled=true;
  try{
    await api('/api/jobs/'+enc(id)+'/stop',{method:'POST'});notify('待機中の実行を停止しました。');
    if(state.route.view==='jobs')await route();
  }catch(err){button.disabled=false;notify(err.message)}
}
async function exportSample(button) {
  const selection=state.trends.exportSample;
  if(!selection?.ids.length) return;
  button.disabled=true;
  try{
    const response=await fetch('/api/jobs/'+enc(state.data.job.id)+'/sample.csv',jsonPost(selection));
    if(!response.ok){
      const error=await response.json().catch(()=>null);
      throw Error(typeof error?.detail==='string'?error.detail:'抽出CSVを保存できませんでした。');
    }
    const url=URL.createObjectURL(await response.blob());
    const link=document.createElement('a');
    link.href=url;
    link.download=['sample',selection.row,selection.col,selection.mode,selection.ids.length,'seed',selection.seed].join('-')+'.csv';
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(()=>URL.revokeObjectURL(url),30000);
  }catch(error){notify(error.message)}
  finally{button.disabled=false}
}
async function selectDraw(seed) {
  const {job,sample}=state.data;
  // Keep the sample reproducible after a refresh or a round trip to a trace.
  const fragment='#trends/'+enc(job.id)+(seed==null?'':'/sample/'+enc(seed));
  window.history.replaceState(null,'',fragment);
  state.route=currentRoute();
  state.trends.page=0;
  state.trends.cell='';
  if(seed==null||seed===sample.seed){
    ++epoch;
    main.setAttribute('aria-busy','false');
    state.data.sampled=seed!=null;
    draw();
  }else{
    $('#draw-form')?.querySelectorAll('button,input').forEach(el=>{el.disabled=true});
    await route();
  }
  if(location.hash===fragment) $('[data-draw][aria-pressed=true]')?.focus({preventScroll:true});
}
document.addEventListener('click',event=>{
  const el=event.target.closest('button,a');if(!el)return;
  if(el.id==='menu-toggle'){menu(!$('#sidebar').classList.contains('open'));return}
  if(el.id==='scrim'){menu(false);return}
  if(el.closest('.sidebar')&&$('#sidebar').classList.contains('open'))menu(false);
  if(el.classList.contains('skip')){event.preventDefault();main.focus();return}
  if(el.dataset.provider){state.reportProvider=el.dataset.provider;draw();return}
  if(el.dataset.wire){
    showWire(el.dataset.wire);return;
  }
  if(el.dataset.wireStep||el.dataset.wirePair){
    const list=filteredEvents(state.data,state);
    const i=Math.max(0,list.findIndex(e=>String(e.id)===state.seqId));
    const target=el.dataset.wirePair?list.find(e=>String(e.id)===el.dataset.wirePair):list[i+Number(el.dataset.wireStep)];
    if(target){
      showWire(String(target.id));
      const row=document.querySelector('button[data-wire][aria-pressed=true]');
      const scroll=row?.closest('.sequence-scroll');
      if(row&&scroll&&row.getBoundingClientRect().bottom>scroll.getBoundingClientRect().bottom)
        scroll.scrollTop+=row.getBoundingClientRect().bottom-scroll.getBoundingClientRect().bottom;
      if(row&&scroll&&row.getBoundingClientRect().top<scroll.getBoundingClientRect().top+48)
        scroll.scrollTop-=scroll.getBoundingClientRect().top+48-row.getBoundingClientRect().top;
      const selector=el.dataset.wirePair?'[data-wire-pair]':'[data-wire-step="'+el.dataset.wireStep+'"]:not(:disabled)';
      $('#wire-payload')?.querySelector(selector)?.focus({preventScroll:true});
    }
    return;
  }
  const act=el.dataset.action;
  if(act==='export-sample'){void exportSample(el);return}
  if(el.dataset.draw){
    const seed=state.data.sample.seed;
    if(el.dataset.draw==='random'){
      let next=seed;
      while(next===seed) next=crypto.getRandomValues(new Uint32Array(1))[0];
      void selectDraw(next);
    }else void selectDraw(el.dataset.draw==='all'?null:seed);
    return;
  }
  if(el.matches('[data-trend-cell],[data-trend-mode],[data-trend-action]')){
    clickTrend(state.trends,el);
    draw();
    if(el.dataset.trendMode) $('[data-trend-mode][aria-pressed=true]')?.focus({preventScroll:true});
    else if(el.dataset.trendAction==='reset') $('#trend-job')?.focus({preventScroll:true});
    else $('#trend-results')?.focus();
    return;
  }
  if(act==='restore-desc'){
    document.querySelectorAll('#manifest-form textarea').forEach(input=>{input.value=input.defaultValue});
    return;
  }
  if(act==='use-profile'){
    if(state.chatBusy){notify('対話の処理が終了してから新しい対話を開いてください。');return}
    setChat('');state.draft=newDraft();state.chatError='';state.config.profile_id=state.profileBase;
    location.hash='chat';return;
  }
  if(act==='refresh'){void route();void updateHealth()}
  if(act==='next-page'||act==='prev-page'){state.page=Math.max(0,state.page+(act==='next-page'?1:-1));void route()}
  if(act==='stop-job')void stopJob(el);
  if(act==='new-chat'&&!state.chatBusy){setChat('');state.draft=newDraft();state.chatError='';void route()}
  if(act==='resume-chat'){
    if(state.chatBusy){notify('実行中のターンが完了したら、対話を切り替えられます。');return}
    setChat(el.dataset.id);state.draft=newDraft();state.chatError='';location.hash='chat';
  }
});
document.addEventListener('input',event=>{
  if(state.route?.view==='chat'&&event.target.closest('form,fieldset'))syncChatInputs();
  if(state.route?.view==='profiles'&&event.target.closest('#profile-form'))state.profileDraft=readProfileForm($('#profile-form'));
});
document.addEventListener('change',event=>{
  const el=event.target;
  if(el.id==='manifest-file'){void previewFile(state);return}
  if(el.id.startsWith('trend-')){
    if(changeTrend(state.trends,el)){
      draw();
      document.getElementById(el.id)?.focus({preventScroll:true});
    }
    return;
  }
  if(el.id==='profile-base'){
    state.profileBase=el.value;
    state.profileDraft=state.data.profiles.find(p=>p.id===el.value)||state.data.defaults;
    draw();return;
  }
  if(['seq-turn','seq-view','seq-call'].includes(el.id)){
    state.seqTurn=$('#seq-turn').value;state.seqView=$('#seq-view').value;
    state.seqCall=el.id==='seq-call'?el.value:'';state.seqId='';
    $('#sequence-region').innerHTML=sequence(state.data,state);
    document.getElementById(el.id)?.focus({preventScroll:true});return;
  }
  if(el.id==='source-filter'||el.id==='extra-filter'){
    state.source=$('#source-filter').value;state.onlyExtra=$('#extra-filter').checked;draw();
  }
  if(['event-turn','event-layer','event-call'].includes(el.id)){
    state.eventTurn=$('#event-turn').value;state.eventLayer=$('#event-layer').value;
    state.eventCall=$('#event-call').value;
    $('#events').innerHTML=eventList(state.data.events.filter(e=>e.layer!=='sequence'),state.eventTurn,state.eventLayer,state.eventCall);
  }
  if(el.id==='chat-provider'){
    $('#model-field').hidden=el.value!=='bedrock';
    $('#mode-note').textContent=el.value==='bedrock'?'Bedrockにプロンプトとツール結果を送信します。':'固定応答は通信経路と評価処理を確認するためのモードです。';
  }
  if(el.id==='chat-phase'){
    document.querySelectorAll('input[name="expected"]').forEach(box=>{box.checked=el.value==='combined'||box.value===(el.value==='booking'?'get_kyc':'get_location')});
  }
  if(state.route?.view==='chat')syncChatInputs();
  if(el.id==='csv-file')changeFile(el.files[0]);
});
document.addEventListener('submit',event=>{
  if(event.target.id==='draw-form'){event.preventDefault();void selectDraw($('#draw-seed').valueAsNumber)}
  if(event.target.id==='chat-form'){event.preventDefault();void sendTurn()}
  if(event.target.id==='profile-form'){event.preventDefault();void saveProfile()}
  if(event.target.id==='job-form'){event.preventDefault();void submitJob()}
  if(event.target.id==='manifest-form'){event.preventDefault();void submitJob(true)}
});
for(const kind of ['dragenter','dragover','dragleave','drop']){
  document.addEventListener(kind,event=>{
    const drop=event.target.closest('#drop-zone');if(!drop)return;
    event.preventDefault();drop.classList.toggle('hover',kind==='dragenter'||kind==='dragover');
    if(kind==='drop'&&!state.uploadBusy)changeFile(event.dataTransfer.files[0]);
  });
}
document.addEventListener('keydown',event=>{if(event.key==='Escape')menu(false)});
window.matchMedia('(max-width: 850px)').addEventListener('change',()=>menu(false));
window.addEventListener('hashchange',route);
let polling=false;
async function poll(){
  if(document.hidden||polling)return;
  polling=true;
  const routeKey=epoch;
  try{
    if(state.route?.view==='jobs'&&!state.uploadBusy&&$('#jobs-table')){
      const data=await api('/api/jobs');
      if(routeKey===epoch&&$('#jobs-table')){state.data.jobs=data.jobs;$('#jobs-table').innerHTML=jobTable(data.jobs)}
    }else if(state.route?.view==='chat'&&state.data?.run?.status==='running'&&!state.chatBusy){
      await route();
    }
  }catch(err){if(routeKey===epoch&&$('#jobs-table'))$('#jobs-table').innerHTML=errorHtml(err)}
  finally{polling=false}
}
setInterval(poll,4000);
setInterval(()=>{if(!document.hidden)void updateHealth()},30000);
void route();void updateHealth();


