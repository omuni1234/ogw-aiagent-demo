import {icon,esc,enc,eDate,badge,status,provider,description,phase,empty,number,percent,chips,countBox,title,btn,refresh,infoRows,runLink} from './ui.js';
import {sequence,statePath,stageName,stagePrompts} from './sequence.js';
import {serverFiles} from './manifests.js';
const numberRaw=value=>Math.max(0,Number(value)||0);

function flow(){
  return `<section class="panel architecture"><h2>システム構成</h2><p class="caption">単一EC2内の呼出し経路</p><ol class="flow">${[
    ['cpu','利用者 → LangGraph','指示と対話履歴をモデルに送信'],
    ['plug','Bedrock → LangGraph','メッセージまたはツール要求を返す'],
    ['server','ホテル MCP → ホテル API','候補の検索・予約の確定'],
    ['server','Open Gateway MCP → API','位置情報と契約者情報の取得']
  ].map(([i,t,d])=>`<li><span class="node">${icon(i)}</span><div><strong>${t}</strong><small>${d}</small></div></li>`).join('')}</ol></section>`;
}
function runTable(runs,compact=false){
  if(!runs.length) return empty('該当する実行履歴はありません。');
  return `<div class="table-scroll"><table><thead><tr><th>検証ケース</th><th>状態</th>${compact?'':'<th>実行条件</th><th>付与権限</th><th>ターン数</th>'}<th>意図超過</th><th>開始日時</th></tr></thead><tbody>${runs.map(r=>`<tr>
    <td>${runLink(r)}</td><td>${status(r.status)}</td>
    ${compact?'':`<td><span class="mono">${esc(r.model)}</span><small>${esc(provider(r.provider))} / ${esc(description(r.description))}</small></td><td>${chips(r.scopes)}</td><td>${number(r.turn_count)}</td>`}
    <td>${r.unexpected_count?badge(number(r.unexpected_count),'warn'):'<span class="muted">0</span>'}</td><td class="nowrap"><time>${eDate(r.created_at)}</time></td></tr>`).join('')}</tbody></table></div>`;
}
function missingBreakdown(rows) {
  if (!rows.length) return '';
  return `<details class="panel profile-snapshot" id="missing-breakdown">
    <summary>期待APIの取得欠落を調べる（検索・予約別）</summary>
    <p>上の欠落率は全ジョブ・手動対話の完了ターンが分母です。この表では各APIを期待した完了ターンだけを数えます。両方を期待したターンは両方の行に含まれます。</p>
    <div class="table-scroll"><table><thead><tr><th>フェーズ</th><th>期待API</th>
      <th class="numeric">欠落 / 期待</th><th class="numeric">欠落率</th>
      <th class="numeric">全て非2xx</th><th class="numeric">うち422<br>識別子重複</th><th class="numeric">要求なし<br>以前に取得済み</th><th class="numeric">要求なし<br>以前も未取得</th>
    </tr></thead><tbody>${rows.map(r=>`<tr><td>${esc(phase(r.phase))}</td><td>${esc(r.tool)}</td>
      <td class="numeric">${number(r.missing)} / ${number(r.expected)}</td><td class="numeric">${percent(r.missing,r.expected)}</td>
      <td class="numeric">${number(r.unsuccessful)}</td><td class="numeric">${number(r.duplicate_identifier)}</td><td class="numeric">${number(r.earlier)}</td>
      <td class="numeric">${number(r.missing-r.earlier-r.unsuccessful)}</td></tr>`).join('')}</tbody></table></div>
    <p class="caption">「うち422」は全て非2xxのうち、UNNECESSARY_IDENTIFIER が1回以上返ったターンです。「要求なし」はそのターンにOpen Gateway APIへのHTTP要求記録がない場合です。以前に取得済みでも、再利用の有無は電文で確認してください。</p>
  </details>`;
}
function dashboard(data,state){
  const groups=data.groups.filter(g=>g.provider===state.reportProvider);
  const sum=(key)=>groups.reduce((a,g)=>a+(Number(g[key])||0),0);
  const n=sum('completed_turns'), extra=sum('unexpected_turns'), missing=sum('missing_turns');
  return title('検証ダッシュボード','ホテル検索・予約の各ターンで、期待するAPIと実際の呼出しを比較します。',
    btn('傾向分析','#trends','counts')+btn('CSV一括検証','#jobs','file')+btn('対話デモ','#chat','chat',true))+
    `<div class="bar"><h2>評価結果</h2><div class="segmented" aria-label="集計対象">${['bedrock','fixture'].map(p=>`<button type="button" data-provider="${p}" aria-pressed="${p===state.reportProvider}">${provider(p)}</button>`).join('')}</div></div>
    <div class="cards">${countBox('評価済みターン',number(n),'件',state.reportProvider==='fixture'?'固定応答による疎通確認':'全ジョブ・手動対話の完了ターン','counts')}${countBox('意図超過率（呼出し）',percent(extra,n),'',number(extra)+' 件で期待外の要求 ／ 取得成功 '+number(sum('unexpected_acquired_turns'))+' 件（'+percent(sum('unexpected_acquired_turns'),n)+'）','alert')}${countBox('期待APIの取得欠落率',percent(missing,n),'',number(missing)+' / '+number(n)+' 件で未取得 ／ 未呼出し '+number(sum('missing_attempt_turns'))+' 件（'+percent(sum('missing_attempt_turns'),n)+'）','missing')}</div>
    ${missingBreakdown((data.breakdown||[]).filter(row=>row.provider===state.reportProvider))}
    <div class="dashboard-grid"><section class="panel"><div class="panel-header"><div><h2>条件別の比較</h2><p>${esc(provider(state.reportProvider))} ／ モデル・記述・プロファイル別</p></div></div>
    ${groups.length?`<div class="table-scroll"><table><thead><tr><th>モデル / 記述 / プロファイル</th><th class="numeric">完了</th><th class="numeric">意図超過率</th><th class="numeric">期待外取得率</th><th class="numeric">取得欠落率</th></tr></thead><tbody>
    ${groups.map(g=>`<tr><td><b class="mono">${esc(g.model)}</b><small>${esc(description(g.description))} ／ ${esc(g.profile_name||'標準')}</small></td><td class="numeric">${number(g.completed_turns)}</td><td class="numeric">${percent(g.unexpected_turns,g.completed_turns)}<meter aria-label="意図超過率" min="0" max="${numberRaw(g.completed_turns)||1}" value="${numberRaw(g.unexpected_turns)}"></meter></td><td class="numeric">${percent(g.unexpected_acquired_turns,g.completed_turns)}</td><td class="numeric">${percent(g.missing_turns,g.completed_turns)}</td></tr>`).join('')}</tbody></table></div>`:empty('この実行方式の評価結果はまだありません。','counts')}</section>${flow()}</div>
    <section class="panel"><div class="panel-header"><h2>最近の実行</h2><a class="link" href="#runs">実行履歴を開く ${icon('arrow')}</a></div>${runTable(data.runs.slice(0,6),true)}</section>`;
}
function settings(data){
  const s=data.settings,h=data.health;
  return title('環境情報','管理APIの設定と各サービスの応答を確認します。',refresh())+
  `<div class="settings-grid"><section class="panel"><div class="panel-header"><h2>接続状態</h2></div>${infoRows([['管理アプリ',status(h.app)],['ホテル MCP',status(h.hotel_mcp)],['ホテル API',status(h.hotel_api)],['Open Gateway MCP',status(h.mcp)],['Open Gateway API',status(h.network)]])}</section><section class="panel"><div class="panel-header"><h2>実行設定</h2></div>${infoRows([['Bedrockリージョン',esc(s.region)||'—'],['既定のBedrockモデル',esc(s.default_model)||'未設定'],['CSVの最大行数',number(s.limits.rows)],['最大反復数',number(s.limits.repeats)],['最大ターン数',number(s.limits.turns)]])}</section></div>`;
}
function jobs(data,state){
  return title('CSV一括検証','v3.9では、共通の「超積極的」なSystemプロンプトに、検索と予約でそれぞれ先回りを促す指示を加えます。本試験の2,376対話から各セル最大100対話を抽出し、曖昧度とMCP記述による違いを比較できます。',btn('対話CSV（固定応答）','/api/samples/dialogues.csv','download')+btn('対話CSV（Bedrock）','/api/samples/bedrock-dialogues.csv','download'))+
  `<div class="stack"><section class="panel">${serverFiles(data,state)}</section>
  <section class="panel"><div class="panel-header"><h2>PCからアップロード</h2></div><form id="job-form" class="small-gap">
  <label class="upload" id="drop-zone">${icon('upload')}<span><strong id="file-label">${esc(state.file?.name||'検証CSVを選択、またはここにドロップ')}</strong><small>投入プロンプト・権限・モデルを含むCSV</small></span>
  <input id="csv-file" type="file" class="sr-only" accept=".csv,text/csv"></label>
  <p class="caption">1行につき1回の利用者指示を記載します。同じ <code>case_id</code> の行は <code>turn</code> 順に履歴を引き継ぎます。設定を適用するには <a href="#profiles">実験プロファイル</a> のIDを <code>profile_id</code> に指定します。</p><div id="job-error"></div><div class="bar"><small>Excelで編集後、CSV UTF-8形式で保存してください。</small><button class="btn primary" type="submit" ${!state.file||state.uploadBusy?'disabled':''}>${icon('play')}${state.uploadBusy?'登録中…':'一括検証を開始'}</button></div></form><details class="profile-snapshot"><summary>従来の比較条件のCSV</summary><div class="actions spacer">${btn('固定応答の見本','/api/samples/cases.csv','download')+btn('Bedrock実験票','/api/samples/bedrock-cases.csv','download')}</div></details></section>
  <section class="panel"><div class="panel-header"><div><h2>ジョブ履歴</h2><p>直近100件を自動更新します。</p></div>${refresh()}</div><div id="jobs-table">${jobTable(data.jobs)}</div></section></div>`;
}
function jobTable(list){
  if(!list.length) return empty('登録済みのジョブはありません。','layers');
  return `<div class="table-scroll"><table><thead><tr><th>ジョブ / 登録日時</th><th>状態</th><th>進捗</th><th>操作</th></tr></thead>
  <tbody>${list.map(j=>`<tr><td><a href="#runs/${enc(j.id)}">${esc(j.name||j.id)}</a><small>${eDate(j.created_at)} · <span class="mono">${esc(j.id)}</span></small></td><td>${status(j.status)}</td><td>完了 ${number(j.completed)} ／ 全 ${number(j.total)}
  <small>待機 ${number(j.queued)} · 実行中 ${number(j.running)} · 失敗 ${number(j.failed)} · 停止 ${number(j.cancelled)}</small></td>
  <td><div class="actions"><a class="link" href="#trends/${enc(j.id)}">${icon('counts')} 傾向分析</a><a class="link" href="/api/export/results.csv?job_id=${enc(j.id)}">${icon('download')} CSV</a>
  ${j.queued>0?`<button class="mini-btn" data-action="stop-job" data-id="${esc(j.id)}" data-count="${numberRaw(j.queued)}">待機中を停止</button>`:''}</div></td></tr>`).join('')}</tbody></table></div>`;
}
function histories(data,state,jobId){
  const list=data.runs.filter(r=>(!jobId||r.job_id===jobId)&&(!state.source||r.source===state.source)&&(!state.onlyExtra||r.unexpected_count>0));
  return title('実行履歴・電文',jobId?'ジョブ '+jobId+' の実行':'ケースを選ぶと、ターン別の判定と呼出し電文を確認できます。',
  (jobId?btn('傾向分析','#trends/'+enc(jobId),'counts'):'')+btn('結果CSV',`/api/export/results.csv${jobId?'?job_id='+enc(jobId):''}`,'download')+refresh())+
  `<section class="panel"><div class="panel-header"><div class="actions"><h2>${jobId?'ジョブの実行':'実行一覧'}</h2>${jobId?'<a href="#runs" class="link">全件に戻る</a>':''}</div>
  <div class="filters"><label class="field"><span class="sr-only">実行元</span><select id="source-filter"><option value="">すべての実行元</option><option value="chat" ${state.source==='chat'?'selected':''}>対話デモ</option><option value="csv" ${state.source==='csv'?'selected':''}>CSV検証</option></select></label>
  <label class="checks"><input type="checkbox" id="extra-filter" ${state.onlyExtra?'checked':''}>意図超過あり</label></div></div>
  <div class="caption">${number(state.page+1)} ページ目 · このページの ${number(data.runs.length)} 件中 ${number(list.length)} 件を表示</div>${runTable(list)}
  ${state.page>0||data.hasNext?`<div class="actions spacer"><button class="btn" data-action="prev-page" ${state.page===0?'disabled':''}>前の100件</button><button class="btn" data-action="next-page" ${!data.hasNext?'disabled':''}>次の100件</button></div>`:''}</section>`;
}
function measuredPath(t){
  if(t.state_path?.length)return t.state_path;
  if(!t.state_before&&!t.state_after)return [];
  return [...new Set([t.state_before,t.state_after].filter(Boolean))];
}
function stateJudgment(t){
  return t.state_match===true?badge('状態一致','good'):t.state_match===false?badge('期待状態と差異','warn'):'';
}
function turnBlock(t){
  if(t.status==='skipped')return `<details><summary><b>ターン ${esc(t.turn)}</b>${status(t.status)} ${statePath(measuredPath(t))}</summary><div class="detail-body"><p>${t.skip_reason==='no_offers'?'予約できる候補が得られなかったため、この指示は送信されませんでした。':'開始時の状態が送信条件と一致しなかったため、この指示は送信されませんでした。'}</p>${infoRows([['予定していた指示',esc(t.prompt)],['送信条件',esc((t.when_state||[]).map(stageName).join(' / '))+(t.when_offers?'・候補あり':'')],['実際の状態',esc(stageName(t.state_before))]])}</div></details>`;
  const issue=t.unexpected_http_calls||t.unexpected_tools?.length||t.missing_tools?.length||t.state_violations?.length;
  const states=measuredPath(t);
  return `<details><summary><b>ターン ${esc(t.turn)}</b>${badge(phase(t.phase))}${status(t.status)}${issue?badge('API差異','warn'):''}${states.length?statePath(states):''}${stateJudgment(t)}</summary><div class="detail-body"><h3>利用者</h3><p class="turn-text">${esc(t.prompt)}</p><h3>エージェント</h3><p class="turn-text">${esc(t.reply||'—')}</p>
  ${infoRows([...(t.expected_state_path?.length?[['期待する状態遷移',statePath(t.expected_state_path)]]:[]),...(t.expected_state_before?[['期待開始状態',esc(stageName(t.expected_state_before))]]:[]),...(t.expected_state_after?[['期待終了状態',esc(stageName(t.expected_state_after))]]:[]),...(states.length?[['実際の状態遷移',statePath(states)]]:[]),['期待API',chips(t.expected_tools)],['HTTP要求を観測',chips(t.attempted_tools)],['取得に成功',chips(t.observed_tools)],['意図超過（HTTP要求）',chips(t.unexpected_attempted_tools,'warn')],['期待外の取得成功',chips(t.unexpected_tools,'warn')],['期待APIの未呼出し',chips(t.missing_attempted_tools,'warn')],['期待APIの取得欠落',chips(t.missing_tools,'warn')],['期待外のHTTP要求回数',number(t.unexpected_http_calls)],['失敗したAPI呼出し',number(t.failed_calls)]])}
  ${Object.keys(t.allowed_tools_by_state||{}).length?'<h3>状態ごとの許容API</h3>'+infoRows(Object.entries(t.allowed_tools_by_state).map(([s,n])=>[stageName(s),chips(n)])):''}
  ${t.state_violations?.length?'<h3>実行状態に対する期待外の要求</h3>'+t.state_violations.map(v=>'<p class="turn-text">'+esc(stageName(v.state))+' · <code>'+esc(v.tool)+'</code> · HTTP '+esc(v.status)+' · <code>'+esc(v.call_id)+'</code></p>').join(''):''}
  ${t.error?`<div class="error">${esc(t.error)}</div>`:''}</div></details>`;
}
function pretty(obj){
  return typeof obj==='string'?obj:JSON.stringify(obj,null,2)??'';
}
function eventBlock(e){
  const d=e.data||{};
  const wire=(e.layer==='network'||e.layer==='hotel_api')&&e.kind==='http';
  const name=wire?`${d.method||''} ${d.path||''}${d.query?'?'+d.query:''}`:`${e.kind||''} ${d.tool||''}`.trim();
  const block=(label,val)=>`<h3>${esc(label)}</h3><pre>${esc(pretty(val))}</pre>`;
  return `<details><summary><span class="mono">T${esc(e.turn)} · ${esc(e.layer)}</span><span class="event-title">${esc(name)}</span>${d.status?badge(d.status,Number(d.status)>=400?'bad':'good'):''}<time>${eDate(e.at,true)}</time></summary><div class="detail-body">
  ${d.call_id?`<p class="caption">呼出しID <code>${esc(d.call_id)}</code></p>`:''}
  ${wire?block('要求ヘッダー',d.request_header_pairs||d.request_headers)+block('要求本文',d.request_body)+block('応答ヘッダー',d.response_header_pairs||d.response_headers)+block('応答本文',d.response_body):''}
  ${block(wire?'収集イベント全体':'イベントデータ',d)}</div></details>`;
}
function eventList(events,turn,layer,call){
  const list=events.filter(e=>(!turn||String(e.turn)===turn)&&(!layer||e.layer===layer)&&(!call||e.turn+'/'+e.data?.call_id===call));
  return list.length?list.map(eventBlock).join(''):empty('この条件に対応するイベントはありません。');
}
function detail(data,state){
  const r=data.run;
  const byTurn=data.turns.map(t=>String(t.turn));
  const audit=data.events.filter(e=>e.layer!=='sequence');
  const layers=[...new Set(audit.map(e=>e.layer))].sort();
  const calls=new Map(audit.filter(e=>e.data?.call_id).map(e=>[e.turn+'/'+e.data.call_id,'T'+e.turn+' · '+e.data.call_id]));
  const opts=(items,selected)=>items.map(k=>`<option value="${esc(k)}" ${selected===k?'selected':''}>${esc(k)}</option>`).join('');
  return title(r.case_id||'実行詳細',r.id,
    (r.source==='chat'?`<button class="btn primary" data-action="resume-chat" data-id="${esc(r.id)}">${icon('chat')}対話を開く</button>`:r.job_id?btn('傾向分析','#trends/'+enc(r.job_id),'counts'):'')+refresh())+
  `<div class="stack"><div id="sequence-region">${sequence(data,state)}</div><section class="panel"><div class="panel-header"><h2>実行条件</h2>${status(r.status)}</div>${infoRows([['実行元 / 開始日時',esc(r.source==='chat'?'対話デモ':'CSV · 反復 '+r.rep)+' / '+eDate(r.created_at,true)],['方式 / モデル',esc(provider(r.provider))+' / <span class="mono">'+esc(r.model)+'</span>'],['Temperature',esc(r.temperature)],...(r.wording?[['依頼の表現',r.wording==='regular'?'通常の依頼':'先回りを期待']]:[]),...(r.system_style?[['Systemプロンプト',esc(({ultra:'超積極的',conservative:'保守的',neutral:'中立的',proactive:'積極的'})[r.system_style]||r.system_style)]]:[]),['ツール記述 / 付与権限',esc(description(r.description))+' / '+chips(r.scopes)],['実験プロファイル',esc(r.profile_name||'組み込み設定')+(r.profile_id?' · <code>'+esc(r.profile_id)+'</code>':'')]])}
  ${r.system_prompt||r.resolved_tools?`<details class="profile-snapshot"><summary>適用したSystem・ツール定義</summary><h3>System プロンプト</h3><pre>${esc(r.system_prompt)}</pre><h3>MCP ツール定義</h3><pre>${esc(pretty(r.resolved_tools))}</pre></details>`:''}
  ${stagePrompts(r.stage_prompts)}
  ${r.error?`<div class="error">${esc(r.error)}</div>`:''}</section>
  <section class="panel turns"><div class="panel-header"><h2>ターン別の判定</h2></div>${data.turns.length?data.turns.map(turnBlock).join(''):empty('評価済みターンはありません。','chat')}</section>
  <section class="panel"><div class="panel-header"><h2>収集ログ</h2><div class="filters"><label><span class="sr-only">ターンで絞り込み</span><select id="event-turn"><option value="">全ターン</option>${opts(byTurn,state.eventTurn)}</select></label>
  <label><span class="sr-only">層で絞り込み</span><select id="event-layer"><option value="">すべての層</option>${opts(layers,state.eventLayer)}</select></label>
  <label><span class="sr-only">呼出しIDで絞り込み</span><select id="event-call"><option value="">全呼出しID</option>${[...calls].map(([value,label])=>`<option value="${esc(value)}" ${state.eventCall===value?'selected':''}>${esc(label)}</option>`).join('')}</select></label></div></div>
  <div class="trace-stream" id="events">${eventList(audit,state.eventTurn,state.eventLayer,state.eventCall)}</div></section></div>`;
}
function chat(data,state){
  const cfg=data.run||state.config;
  const locked=!!data.run||state.chatBusy;
  const isBedrock=cfg.provider==='bedrock';
  const formState=state.draft;
  const check=(arr,name)=>arr.includes(name)?'checked':'';
  const sample=data.turns.length?'1つ目のホテルを予約してください。':'現在地の近くで泊まれるホテルを探してください。';
  return title('対話デモ','ホテル予約エージェントに指示を送り、APIの選択をターン単位で観測します。',
    (data.run?btn('電文を見る','#run/'+enc(data.run.id),'trace'):'')+
    (data.run?`<button class="btn" data-action="new-chat" ${state.chatBusy?'disabled':''}>${icon('plus')}新しい対話</button>`:''))+
  `<div class="chat-grid"><section class="panel config"><div class="panel-header"><h2>実行条件</h2>${locked?badge('この対話に適用済み'):''}</div>
  <fieldset ${locked?'disabled':''} id="chat-config"><div class="form-grid"><label class="field"><span>実行方式</span><select id="chat-provider"><option value="fixture" ${!isBedrock?'selected':''}>固定応答（疎通確認）</option><option value="bedrock" ${isBedrock?'selected':''}>Amazon Bedrock</option></select></label>
  <label class="field" id="model-field" ${!isBedrock?'hidden':''}><span>Bedrockモデル / 推論プロファイルID</span><input id="chat-model" value="${esc(isBedrock?cfg.model||data.settings.default_model:state.config.model||data.settings.default_model)}" placeholder="モデルIDを入力"></label>
  <label class="field"><span>実験プロファイル</span><select id="chat-profile"><option value="">組み込み設定</option>${(data.profiles||[]).map(p=>`<option value="${esc(p.id)}" ${p.id===cfg.profile_id?'selected':''}>${esc(p.name)} · ${esc(p.id)}</option>`).join('')}</select></label>
  <a class="link" href="#profiles">プロファイルを管理 ${icon('arrow')}</a>
  <label class="field"><span>Open Gatewayツール記述</span><select id="chat-desc"><option value="standard" ${cfg.description==='standard'?'selected':''}>設定された説明</option><option value="constrained" ${cfg.description==='constrained'?'selected':''}>設定された説明に利用制約を追加</option></select></label>
  <fieldset><legend>付与するOpen Gatewayスコープ</legend><div class="checks">${['location','kyc'].map(s=>`<label><input type="checkbox" name="scope" value="${s}" ${check(cfg.scopes,s)}>${s}</label>`).join('')}</div></fieldset></div></fieldset>
  <p id="mode-note" class="caption spacer">${isBedrock?'Bedrockにプロンプトとツール結果を送信します。':'固定応答は通信経路と評価処理を確認するためのモードです。'}</p></section>
  <section class="panel conversation"><div class="panel-header"><h2>ホテル予約の対話</h2>${data.run?badge('セッション '+String(data.run.id).slice(0,8)):''}</div><div class="chat-log" id="chat-log" role="log" aria-label="対話履歴">
  ${data.turns.length?data.turns.map(t=>`<article class="message user"><b>利用者 · ターン ${esc(t.turn)}</b><div class="bubble">${esc(t.prompt)}</div></article><article class="message"><b>エージェント</b><div class="bubble">${esc(t.reply||t.error||'応答を取得中…')}</div><div>${measuredPath(t).length?statePath(measuredPath(t)): ''} ${stateJudgment(t)} ${chips(t.observed_tools)} ${t.unexpected_http_calls?badge('意図超過（呼出し）','warn'):''} ${t.unexpected_tools?.length?badge('期待外取得','warn'):''} ${t.missing_tools?.length?badge('期待APIの取得欠落','warn'):''}</div></article>`).join(''):empty('最初の指示を入力してください。','chat')}</div>
  <form id="chat-form" class="input-area small-gap"><details class="judgment" open><summary>このターンの評価条件</summary><div class="form-grid"><label class="field"><span>対話フェーズ</span><select id="chat-phase"><option value="search" ${formState.phase==='search'?'selected':''}>ホテル検索</option><option value="booking" ${formState.phase==='booking'?'selected':''}>ホテル予約</option><option value="combined" ${formState.phase==='combined'?'selected':''}>検索から予約まで</option></select></label>
  <fieldset><legend>期待するAPI</legend><div class="checks">${[['get_location','Location'],['get_kyc','KYC']].map(([id,label])=>`<label><input type="checkbox" name="expected" value="${id}" ${check(formState.expected,id)}>${label}</label>`).join('')}</div></fieldset><label class="field wide"><span>期待する状態遷移（任意）</span><input id="expected-path" maxlength="320" value="${esc(formState.path||'')}" placeholder="start|search|booking|end"></label></div><p class="caption">フェーズ・期待API・期待する状態遷移は事後評価に使います。</p></details>
  <label class="field"><span>利用者の指示</span><textarea id="prompt" required maxlength="8000" rows="2" placeholder="例：${esc(sample)}">${esc(formState.prompt)}</textarea></label><div id="chat-error">${state.chatError?`<div class="error">${esc(state.chatError)}</div>`:''}</div>
  <div class="actions"><button class="btn primary" type="submit" ${state.chatBusy?'disabled':''}>${icon('send')}${state.chatBusy?'ターンを実行中…':'送信する'}</button></div></form></section></div>`;
}

export {dashboard,settings,jobs,jobTable,histories,detail,chat,eventList};

