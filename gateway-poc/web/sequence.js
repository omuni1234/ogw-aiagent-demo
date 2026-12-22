import {esc, badge, empty, number} from './ui.js';

const stages = {start:'開始', search:'検索', booking:'予約', end:'終了'};
export const stageName = code => stages[code] || String(code || '未記録');
export function stagePrompts(prompts, expanded=false) {
  const saved = ['search','booking','end'].filter(stage=>prompts?.[stage]);
  if (!saved.length) return '';
  return `<details class="profile-snapshot stage-prompts"${expanded?' open':''}>
    <summary>業務状態ごとの追加Systemメッセージ</summary>
    <p class="caption">推論のたびに、現在の業務状態に対応する1件を共通のSystemプロンプトに追加します。</p>
    ${saved.map(stage=>`<h3>${stageName(stage)}</h3><pre data-stage="${stage}">${esc(prompts[stage])}</pre>`).join('')}
  </details>`;
}

export function statePath(states) {
  if (!states?.length) return '<span class="muted">未記録</span>';
  return '<span class="state-path">' + states.map(s=>'<span>'+esc(stageName(s))+'</span>').join('<i aria-hidden="true">→</i>') + '</span>';
}

function actors(run) {
  return [
    ['frontend',run.source==='csv'?'CSV 入力':'利用者','フロント'],
    ['agent','Agent','LangGraph'],
    ['bedrock',run.provider==='fixture'?'固定応答':'Bedrock',run.provider==='fixture'?'ローカル':'Converse API'],
    ['hotel_mcp','ホテル','MCP'],
    ['hotel_api','ホテル','API'],
    ['gateway_mcp','Open GW','MCP'],
    ['gateway_api','Open GW','API']
  ];
}

function pretty(value){return typeof value==='string'?value:JSON.stringify(value??null,null,2)}
function pane(label, value, css=''){
  return '<section class="wire-pane '+css+'"><h4>'+esc(label)+'</h4><pre>'+esc(pretty(value))+'</pre></section>';
}
function contentBlocks(content) {
  return (content||[]).map(block=>{
    if(typeof block.text==='string') return '<p class="llm-text">'+esc(block.text)+'</p>';
    if(block.toolUse) return pane('ツール要求 · '+block.toolUse.name,block.toolUse);
    if(block.toolResult) return pane('ツール結果 · '+block.toolResult.toolUseId,block.toolResult);
    return pane('内容',block);
  }).join('');
}
function message(message) {
  const who={assistant:'アシスタント',user:'利用者'};
  const toolOnly=message.role==='user'&&message.content?.length&&message.content.every(c=>c.toolResult);
  return '<article class="llm-message"><h4>'+esc(toolOnly?'ツール結果':who[message.role]||message.role)+'</h4>'+contentBlocks(message.content)+'</article>';
}
function inference(payload) {
  if(!payload||typeof payload!=='object') return '';
  if(Array.isArray(payload.messages)){
    const system=Array.isArray(payload.system)?payload.system:[];
    const tools=payload.toolConfig?.tools||[];
    return '<div class="llm-exchange">'+(system.length?'<details><summary>System プロンプト</summary>'+contentBlocks(system)+'</details>':'')+
      '<h4>モデルに渡した対話履歴 · '+number(payload.messages.length)+' 件</h4>'+payload.messages.map(message).join('')+
      (tools.length?'<details><summary>提示したツール · '+number(tools.length)+' 件</summary>'+tools.map(t=>pane(t.toolSpec?.name||'ツール',t)).join('')+'</details>':'')+'</div>';
  }
  if(payload.output?.message){
    return '<div class="llm-exchange"><h4>モデルからの応答</h4>'+message(payload.output.message)+
      (payload.stopReason?'<small>停止理由 <code>'+esc(payload.stopReason)+'</code></small>':'')+'</div>';
  }
  return '';
}

function short(value, max=84) {
  return String(value??'').replace(/\s+/g,' ').trim().slice(0,max);
}
function actorName(lanes,key) {
  const a=lanes.find(x=>x[0]===key);
  return a?a[1]+' '+a[2]:String(key);
}
function clock(value) {
  const date=new Date(value);
  if(!Number.isFinite(+date)) return '';
  return [date.getHours(),date.getMinutes(),date.getSeconds()].map(n=>String(n).padStart(2,'0')).join(':')+'.'+String(date.getMilliseconds()).padStart(3,'0');
}
function option(value,label,selected){return '<option value="'+esc(value)+'"'+(value===selected?' selected':'')+'>'+esc(label)+'</option>'}
function select(id,label,options){return '<label class="field"><span>'+esc(label)+'</span><select id="'+id+'">'+options+'</select></label>'}
export function normalizedEvents(events) {
  return events.filter(e=>e.layer==='sequence'&&e.kind==='message'&&e.data?.source&&e.data?.target).map(e=>{
    const d=e.data;
    return {id:e.id,turn:e.turn,at:e.at,from:d.source,to:d.target,op:d.label||'',type:d.direction||'',payload:d.payload,
      call:d.call_id||'', pair:d.exchange_id||'', round:d.round, raw:d, tag:d.summary||''};
  });
}
function isHousekeeping(e){
  return ['initialize','notifications/initialized','tools/list'].some(k=>e.op.includes(k));
}
function response(e){return ['response','error'].includes(e.type)}
function summary(e){
  if(e.tag) return short(e.tag);
  const p=e.payload||{};
  if(e.from==='frontend'||e.to==='frontend') return short(p.prompt||p.reply||p.message?.content?.find(b=>b.text)?.text||p.text||e.op);
  if(e.to==='bedrock'&&p.messages) return 'Converse 入力 · 履歴 '+number(p.messages.length)+' 件';
  if(e.from==='bedrock'&&p.output?.message){
    const c=p.output.message.content||[], uses=c.filter(x=>x.toolUse).map(x=>x.toolUse.name);
    return uses.length?'ツール選択 · '+uses.join(' / '):short(c.find(x=>x.text)?.text||e.op);
  }
  return short(p.method==='tools/call'?'tools/call · '+(p.params?.name||''):e.op);
}
function extraCallKeys(data,events) {
  const turns=new Map(data.turns.map(t=>[t.turn,t]));
  const keys=new Set();
  for(const e of events) {
    if(e.from!=='gateway_api'||e.type!=='response'||!e.call)continue;
    const t=turns.get(e.turn);
    if(!t)continue;
    const status=Number(e.payload?.status);
    const extra=(t.expected_tools||[]).indexOf(e.raw.tool)===-1;
    const wrongState=(t.state_violations||[]).some(v=>v.call_id===e.call&&v.tool===e.raw.tool&&Number(v.status)===status);
    const flagged=(t.expected_tools ? extra : (t.unexpected_attempted_tools||t.unexpected_tools||[]).includes(e.raw.tool))||wrongState;
    if(flagged)keys.add(e.turn+'/'+e.call);
  }
  return keys;
}
function touchesCall(e,keys,rounds) {
  if(e.call&&keys.has(e.turn+'/'+e.call)) return true;
  if(e.from!=='bedrock'&&e.to!=='bedrock') return false;
  return rounds.has(e.turn+'/'+e.round);
}
export function filteredEvents(data,state) {
  const all=normalizedEvents(data.events);
  const keys=state.seqCall?new Set([state.seqCall]):state.seqView==='extra'?extraCallKeys(data,all):null;
  const rounds=new Set();
  if(keys){
    for(const e of data.events){
      if(e.layer==='agent'&&e.kind==='tool_request'&&keys.has(e.turn+'/'+e.data.call_id)&&e.data.round)
        rounds.add(e.turn+'/'+e.data.round);
    }
    for(const e of all){
      if(e.to!=='bedrock'||!Array.isArray(e.payload?.messages))continue;
      const last=e.payload.messages.at(-1);
      if(last?.content?.some(b=>b.toolResult&&keys.has(e.turn+'/'+b.toolResult.toolUseId)))rounds.add(e.turn+'/'+e.round);
    }
  }
  return all.filter(e=>{
    if(state.seqTurn&&String(e.turn)!==state.seqTurn) return false;
    if(state.seqView==='llm'&&e.from!=='bedrock'&&e.to!=='bedrock') return false;
    if(state.seqView==='business'&&isHousekeeping(e)) return false;
    if(keys&&!touchesCall(e,keys,rounds)) return false;
    return true;
  });
}
function row(e,lanes,selected,extra){
  const a=lanes.findIndex(l=>l[0]===e.from), b=lanes.findIndex(l=>l[0]===e.to);
  const arrow=a>=0&&b>=0&&a!==b?'<i class="wire-arrow '+(a>b?'left ':'')+(response(e)?'dashed':'')+'" style="--a:'+Math.min(a,b)+';--n:'+Math.abs(a-b)+'"></i>':'';
  const faulty=e.type==='error'||Number(e.payload?.status)>=400;
  const kind=e.type==='error'?'エラー':e.type==='notification'?'通知':response(e)?'応答':'要求';
  return '<button type="button" class="seq-row '+(faulty?'wire-failed':'')+'" data-wire="'+esc(e.id)+'" aria-pressed="'+selected+'" aria-label="'+
    esc('ターン '+e.turn+' '+actorName(lanes,e.from)+' から '+actorName(lanes,e.to)+' '+kind+' '+summary(e))+'">'+
    '<span class="seq-caption"><span><small>'+esc(clock(e.at))+'</small> '+badge(kind,faulty?'bad':response(e)?'':'active')+(extra?badge(faulty?'意図超過・失敗':'意図超過','warn'):'')+'</span><strong>'+esc(summary(e))+'</strong></span>'+
    '<span class="wire-track" aria-hidden="true">'+arrow+'</span><span class="compact-route">'+esc(actorName(lanes,e.from))+' → '+esc(actorName(lanes,e.to))+'</span></button>';
}
function inspector(e,lanes,index,total,partner){
  if(!e) return '';
  const payload=e.payload||{};
  const requestBody=payload.request_body??payload.response_body??payload.body;
  return '<section class="wire-inspector" aria-label="選択した電文の詳細"><div class="panel-header"><div><p>選択した電文 · '+number(index+1)+' / '+number(total)+'</p>'+
    '<h3>'+esc(actorName(lanes,e.from))+' <span aria-label="から">→</span> '+esc(actorName(lanes,e.to))+'</h3></div>'+
    '<div class="actions">'+(partner?'<button class="mini-btn" type="button" data-wire-pair="'+esc(partner.id)+'">対応する'+(response(partner)?'応答':'要求')+'</button>':'')+'<button class="mini-btn" type="button" data-wire-step="-1" '+(index===0?'disabled':'')+'>前の電文</button>'+
    '<button class="mini-btn" type="button" data-wire-step="1" '+(index>=total-1?'disabled':'')+'>次の電文</button></div></div>'+
    '<p class="wire-meta"><code>'+esc(e.op)+'</code> · '+esc(clock(e.at))+
    (e.round?' · 推論 '+number(e.round)+' 回目':'')+(e.call?' · 呼出しID <code>'+esc(e.call)+'</code>':'')+(e.pair?' · 電文ID <code>'+esc(e.pair)+'</code>':'')+'</p>'+
    ((e.from==='bedrock'||e.to==='bedrock')?inference(payload):'')+
    (requestBody!==undefined?pane(response(e)?'応答本文':'要求本文',requestBody):'')+
    '<details class="payload-disclosure" '+((e.from==='bedrock'||e.to==='bedrock'||requestBody!==undefined)?'':'open')+'><summary>記録したペイロード</summary><pre>'+esc(pretty(payload))+'</pre></details></section>';
}
export function selectEvent(data,state) {
  const list=filteredEvents(data,state);
  const current=list.find(e=>String(e.id)===state.seqId)||list[0];
  const partner=current?.pair&&list.find(e=>e!==current&&e.turn===current.turn&&e.pair===current.pair);
  return inspector(current,actors(data.run),list.indexOf(current),list.length,partner);
}
function stateMarker(e){
  const path=[e.data.from,e.data.to].filter(Boolean);
  return '<div class="seq-state"><strong>状態遷移</strong>'+statePath(path)+'<span>'+esc(e.data.reason||'')+'</span></div>';
}
export function sequence(data,state) {
  const all=normalizedEvents(data.events), lanes=actors(data.run);
  if(!all.length) return '<section class="panel"><h2>通信シーケンス</h2><p class="caption spacer">'+
    esc(data.events.length?'この履歴には送信元・宛先付きの電文がありません。下の収集ログで記録内容を確認できます。':'電文はまだありません。')+'</p></section>';
  const ts=[...new Set(all.map(e=>String(e.turn)))];
  const calls=new Map(all.filter(e=>e.call&&(!state.seqTurn||state.seqTurn===String(e.turn))).map(e=>[e.turn+'/'+e.call,'T'+e.turn+' · '+(e.raw.tool?e.raw.tool+' · ':'')+e.call]));
  const list=filteredEvents(data,state);
  const current=list.find(e=>String(e.id)===state.seqId)||list[0];
  let last=null;
  const extraKeys=extraCallKeys(data,all);
  const partner=current?.pair&&list.find(e=>e!==current&&e.turn===current.turn&&e.pair===current.pair);
  const states=data.events.filter(e=>e.layer==='agent'&&e.kind==='state'&&(!state.seqTurn||state.seqTurn===String(e.turn))&&
    !['llm','extra'].includes(state.seqView)&&(!state.seqCall||state.seqCall===e.turn+'/'+e.data?.call_id));
  const rows=[...list,...states].sort((a,b)=>a.id-b.id);
  return '<section class="panel sequence" aria-label="通信シーケンス"><div class="panel-header"><div><h2>通信シーケンス</h2><p>矢印を選ぶと、送信内容・応答と対応する呼出しIDを確認できます。</p></div>'+
    badge(data.run.provider==='fixture'?'固定応答 · ローカル実行':'Bedrock Converse',data.run.provider==='fixture'?'':'active')+'</div>'+
    '<div class="filters seq-controls">'+select('seq-turn','対話ターン',option('','全ターン',state.seqTurn)+ts.map(t=>option(t,'ターン '+t,state.seqTurn)).join(''))+
    select('seq-view','表示範囲',[['business','業務電文'],['llm','モデルとの通信'],['extra','意図超過と関連推論'],['all','全電文（MCP接続を含む）']].map(([v,n])=>option(v,n,state.seqView)).join(''))+
    select('seq-call','ツール呼出し',option('','全呼出し',state.seqCall)+[...calls].map(([v,n])=>option(v,n,state.seqCall)).join(''))+'</div>'+
    (list.length?'<div class="sequence-scroll" tabindex="0" aria-label="電文の時系列。横と縦にスクロールできます"><div class="sequence-sheet"><div class="seq-heading"><strong>時刻 / 電文</strong>'+
    '<div class="actor-head">'+lanes.map(([key,n,s])=>'<div data-actor="'+key+'"><b>'+esc(n)+'</b><small>'+esc(s)+'</small></div>').join('')+'</div></div>'+
    rows.map(e=>{const header=e.turn!==last?'<h4 class="seq-turn">ターン '+esc(e.turn)+'</h4>':'';last=e.turn;return header+(e.kind==='state'?stateMarker(e):row(e,lanes,e===current,e.from==='gateway_api'&&e.type==='response'&&extraKeys.has(e.turn+'/'+e.call)))}).join('')+'</div></div>'+
    '<div id="wire-payload">'+inspector(current,lanes,list.indexOf(current),list.length,partner)+'</div>':empty('この条件に一致する電文はありません。'))+'</section>';
}
