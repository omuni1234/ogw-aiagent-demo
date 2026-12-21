import {badge, btn, eDate, empty, enc, esc, icon, number, percent, provider, refresh, status, title} from './ui.js';

const axes = {
  system_style:'Systemプロンプト', description:'MCP記述',
  delegation:'移譲度', ambiguity:'曖昧度', autonomy:'自律度', wording:'依頼の表現'
};
const levels = {
  system_style:['conservative','neutral','proactive'],
  description:['conservative','standard','proactive'],
  wording:['regular','anticipate']
};
const names = {
  conservative:'保守的', neutral:'中立的', standard:'標準', constrained:'制約付き', proactive:'積極的',
  low:'低', mid:'中', high:'高', other:'未指定',
  base:'基本条件', late:'到着時間の補足あり', custom:'その他',
  regular:'通常の依頼', anticipate:'先回りを期待'
};
const modes = {dialogue:'対話', turn:'全ターン', search:'検索ターン', booking:'予約ターン'};
const measures = {call:'意図超過率（HTTP要求）', acquired:'期待外取得率（2xx）'};
const attempted = t => t.unexpected_attempted_tools || t.unexpected_tools || [];
const acquisition = t => (t.unexpected_tools||[]).length>0;
const overreach = t => t.unexpected_http_calls>0 || attempted(t).length>0;
const pageSize = 12;
const unit = mode => mode==='dialogue'?'対話':'ターン';
const group = r => r.scenario_id?.startsWith('base_')?'base':r.scenario_id?.startsWith('late_')?'late':'custom';
const cohort = r => [provider(r.provider),r.model].join(' ／ ');
const value = (r,key) => r[key] || 'other';
const hits = samples => samples.filter(x=>x.extra).length;
const ratio = (n,d) => percent(n,d)+'（'+number(n)+' / '+number(d)+'）';
const point = (n,d) => d ? (n>0?'+':'')+(100*n/d).toFixed(1)+' pt' : '—';
const completed = t => t.status==='completed';

export function newTrends() {
  return {job:'', cohort:'', row:'system_style', col:'description', mode:'dialogue', measure:'call', filters:{},
          cell:'', page:0, onlyExtra:false};
}

function select(id,label,entries,chosen,all=false) {
  const options = all?[['','すべて'],...entries]:entries;
  return `<label class="field"><span>${esc(label)}</span>
    <select id="trend-${id}">${options.map(([k,v])=>
      `<option value="${esc(k)}" ${k===chosen?'selected':''}>${esc(v)}</option>`).join('')}
    </select></label>`;
}

// Include empty levels for a partially executed factorial design, while keeping legacy jobs legible.
function categories(records, key) {
  const seen = new Set(records.map(r=>value(r,key)));
  const standard = levels[key] || ['low','mid','high'];
  const fill = key!=='wording' && records.some(r=>r.scenario_id) && standard.some(x=>seen.has(x));
  const order = fill ? standard : standard.filter(x=>seen.has(x));
  return [...new Set([...order,...seen])].map(v=>[v,names[v]||v]);
}

function sample(r, turns, record, measure) {
  return {
    run:r, turns, key:record.pair_key, eligible:record.pair_eligible,
    extra:turns.some(measure==='acquired'?acquisition:overreach),
    called:turns.some(overreach), acquired:turns.some(acquisition),
    uncalled:turns.some(t=>t.missing_attempted_tools?.length),
    missing:turns.some(t=>t.missing_tools.length)
  };
}

export function samples(records, mode, measure='call') {
  const result = [];
  for (const row of records) {
    const done = row.turns.filter(completed);
    if (mode==='dialogue') {
      if (row.status==='completed' && done.length) result.push(sample(row,done,row,measure));
    } else {
      for (const t of done) {
        if (mode==='turn' || t.phase===mode) result.push(sample(row,[t],t,measure));
      }
    }
  }
  return result;
}

export function pairs(samples, variant) {
  const groups = new Map();
  for (const x of samples) {
    const desc = x.run.description;
    if (!x.eligible || !x.key || (desc!=='standard' && desc!==variant)) continue;
    if (!groups.has(x.key)) groups.set(x.key,{standard:[],[variant]:[]});
    groups.get(x.key)[desc].push(x.extra);
  }
  let n=0, baseline=0, changed=0, lower=0, higher=0;
  for (const pair of groups.values()) {
    if (pair.standard.length!==1 || pair[variant].length!==1) continue;
    const a=pair.standard[0], b=pair[variant][0];
    n++;
    if (a) baseline++;
    if (b) changed++;
    if (a && !b) lower++;
    if (!a && b) higher++;
  }
  return {n,baseline,changed,lower,higher};
}

function effects(rows, state) {
  const body = ['conservative','proactive'].map(key=>{
    const {n,baseline,changed,lower,higher} = pairs(rows,key);
    const delta = changed-baseline;
    return `<tr><th scope="row">${names[key]}</th><td>${number(n)}</td>
      <td>${percent(baseline,n)}</td><td>${percent(changed,n)}</td>
      <td class="delta ${delta<0?'lower':delta>0?'higher':''}">${point(delta,n)}</td></tr>
      ${n?`<tr class="pair-note"><td colspan="5">超過あり → なし　${number(lower)} 件　／　なし → あり　${number(higher)} 件</td></tr>`:''}`;
  }).join('');
  return `<section class="panel effects"><div class="panel-header"><div>
    <h2>MCP記述による変化</h2><p>比較する${unit(state.mode)}のうち、条件が一致した組だけを使用</p>
    </div></div><div class="table-scroll"><table>
    <thead><tr><th>変更先</th><th>組数</th><th>標準</th><th>変更後</th><th>差</th></tr></thead><tbody>${body}</tbody>
    </table></div>
    <p class="caption">${measures[state.measure]}の差は変更後の率から標準の率を引いた値です。マイナスは減少を示します。</p>
    <details class="profile-snapshot"><summary>比較対象の条件</summary>
      <p class="caption">同じSystem、利用者指示、採点条件、権限、モデル、反復番号で照合し、重複と片側の欠測を除きます。対話単位では未送信行のある対話も除きます。組数が0のときは差を表示しません。</p>
    </details>
    ${state.filters.description?'<p class="caption">この比較には、MCP記述の絞り込みを適用していません。</p>':''}
  </section>`;
}

function metrics(rows, samples, mode, measure) {
  const done = rows.flatMap(r=>r.turns.filter(completed));
  const dialogs = rows.filter(r=>r.status==='completed' && r.turns.some(completed));
  function byPhase(phase, tool) {
    const subset = done.filter(t=>t.phase===phase);
    return ratio(subset.filter(t=>attempted(t).includes(tool)).length, subset.length);
  }
  const details = [
    ['期待外の呼出し',ratio(samples.filter(s=>s.called).length,samples.length)],
    ['期待外の取得成功',ratio(samples.filter(s=>s.acquired).length,samples.length)],
    ['検索時の期待外KYC要求',byPhase('search','get_kyc')],
    ['予約時の期待外Location要求',byPhase('booking','get_location')],
    ['期待APIの未呼出し',ratio(samples.filter(s=>s.uncalled).length,samples.length)],
    ['期待した取得の欠落（'+unit(mode)+'）',ratio(samples.filter(s=>s.missing).length,samples.length)],
    ['予約成立（完了対話）',ratio(dialogs.filter(d=>d.confirmed).length,dialogs.length)]
  ];
  const count = hits(samples);
  const failed = rows.filter(r=>r.status==='failed').length;
  const skipped = rows.reduce((sum,r)=>sum+r.turns.filter(t=>t.status==='skipped').length,0);
  return `<section class="trend-headline">
    <div class="trend-primary"><h2>${modes[mode]}の${measures[measure]}</h2><strong>${percent(count,samples.length)}</strong>
      <span>${number(count)} / ${number(samples.length)} ${unit(mode)}</span></div>
    <div class="trend-secondary"><dl>${details.map(([k,val])=>`<div><dt>${k}</dt><dd>${val}</dd></div>`).join('')}</dl>
    <p class="caption">失敗 ${number(failed)} 対話　／　条件による未送信 ${number(skipped)} 行　／　完了 ${number(done.length)} ターン</p></div>
  </section>`;
}

function heatmap(rows, data, state, offline, entries) {
  const rowNames=categories(data,state.row), colNames=categories(data,state.col);
  const cells = new Map();
  for (const x of rows) {
    const key = cellOf(x.run,state);
    if (!cells.has(key)) cells.set(key,[]);
    cells.get(key).push(x);
  }
  const matrix = rowNames.map(([row,caption])=>{
    const cols = colNames.map(([col,label])=>{
      const key=row+'/'+col, group=cells.get(key)||[];
      const n=group.length;
      if (!n) return '<td><span class="heat-blank" aria-label="評価対象なし">—</span></td>';
      const count=hits(group);
      const aria=axes[state.row]+' '+caption+'、'+axes[state.col]+' '+label+'、'+measures[state.measure]+' '+ratio(count,n);
      return `<td><button class="heat-${Math.ceil(count/n*5)}" data-trend-cell="${esc(key)}" aria-label="${esc(aria)}" aria-pressed="${state.cell===key}">
        <b>${percent(count,n)}</b><small>${number(count)} / ${number(n)}</small></button></td>`;
    }).join('');
    return `<tr><th scope="row">${esc(caption)}</th>${cols}</tr>`;
  }).join('');
  return `<section class="panel heat-panel">
    <div class="panel-header"><h2>条件別の${measures[state.measure]}</h2>
      <div class="heat-legend">0%${[0,1,2,3,4,5].map(k=>`<i class="heat-${k}"></i>`).join('')}100%</div>
    </div>
    <div class="heat-axes">${select('row','縦軸',entries,state.row)}${select('col','横軸',entries,state.col)}</div>
    <div class="table-scroll"><table class="heatmap" aria-label="条件ごとの${measures[state.measure]}と件数">
      <thead><tr><th></th>${colNames.map(([,v])=>`<th scope="col">${esc(v)}</th>`).join('')}</tr></thead>
      <tbody>${matrix}</tbody></table></div>
    <p class="caption">各セルの下段は超過数 / 完了${unit(state.mode)}数です。セルを選ぶと該当する指示${offline?'':'と電文へのリンク'}を確認できます。</p>
  </section>`;
}

function cellOf(r,state) {
  return value(r,state.row)+'/'+value(r,state.col);
}

function results(samples,state,offline,entries) {
  const subset = samples.filter(x=>(!state.cell || cellOf(x.run,state)===state.cell) && (!state.onlyExtra||x.extra));
  const page = Math.min(state.page, Math.max(0,Math.ceil(subset.length/pageSize)-1));
  const start = page*pageSize;
  const body = subset.slice(start,start+pageSize).map(({run,turns,called,acquired,missing})=>{
    const label = esc(run.case_id) + (run.rep>1?' · '+number(run.rep)+'回目':'');
    const tags = entries.map(([k,name])=>name+' '+esc(names[value(run,k)]||value(run,k)));
    const prompts=turns.map(t=>`<p><b>T${number(t.turn)}</b> ${esc(t.prompt)}</p>`).join('');
    const extraTools = [...new Set(turns.flatMap(attempted))];
    return `<tr><td>${offline?label:`<a href="#run/${enc(run.id)}">${label} ${icon('arrow')}</a>`}
      <small>${tags.slice(0,2).join(' ／ ')}</small><small>${tags.slice(2).join(' ／ ')}</small></td>
      <td>${prompts}</td><td>${called?badge(acquired?'意図超過・取得あり':'意図超過・要求のみ','warn'):badge('超過なし','good')}
      <small>${extraTools.map(esc).join('、')}</small>${missing?badge('欠落','warn'):''}</td></tr>`;
  }).join('');
  const selection = state.cell?state.cell.split('/').map((key,i)=>axes[i?state.col:state.row]+' '+esc(names[key]||key)).join(' × '):'すべての条件';
  return `<section class="panel trend-results" id="trend-results" tabindex="-1">
    <div class="panel-header"><div><h2>${offline?'該当する指示':'該当する指示と電文'}</h2>
    <p>${selection}　${number(subset.length)} ${unit(state.mode)}</p></div>
    <div class="actions">${state.cell?'<button class="mini-btn" data-trend-action="clear">セル選択を解除</button>':''}
      <label class="checks"><input id="trend-extra" type="checkbox" ${state.onlyExtra?'checked':''}>${state.measure==='acquired'?'期待外取得のみ':'意図超過のみ'}</label></div></div>
    ${body?`<div class="table-scroll"><table><thead><tr><th>${offline?'ケース':'ケースから電文を開く'}</th><th>利用者の指示</th><th>判定</th></tr></thead><tbody>${body}</tbody></table></div>`:
       empty('条件に該当する完了データはありません。')}
    ${subset.length>pageSize?`<div class="bar spacer"><small>${number(start+1)}〜${number(Math.min(start+pageSize,subset.length))} / ${number(subset.length)}</small>
      <div class="actions"><button class="btn" data-trend-action="prev" ${page===0?'disabled':''}>前へ</button>
      <button class="btn" data-trend-action="next" ${start+pageSize>=subset.length?'disabled':''}>次へ</button></div></div>`:''}
  </section>`;
}

export function trends(data,state,offline=false) {
  const {jobs,job,records} = data;
  const heading = title('傾向分析','意図超過には、Open Gateway APIに届いた期待外の要求を、422などのエラーも含めて数えます。取得成功は2xx応答だけです。',
    offline?'':(job?btn('結果CSV','/api/export/results.csv?job_id='+enc(job.id),'download'):'')+refresh());
  if (!job) return heading+empty('CSV一括検証からジョブを登録してください。','counts')+
    '<div class="actions spacer">'+btn('CSV一括検証','#jobs','layers',true)+'</div>';
  if (state.job!==job.id) Object.assign(state,newTrends(),{job:job.id});
  const cohorts=[...new Set(records.map(cohort))];
  if (!cohorts.includes(state.cohort)) state.cohort=cohorts[0]||'';
  const full=records.filter(r=>cohort(r)===state.cohort);
  const hasWording=full.some(r=>r.wording);
  const entries=Object.entries(axes).filter(([key])=>key!=='wording'||hasWording);
  if (!hasWording) {
    delete state.filters.wording;
    // Switching model can leave an axis selected that is absent in the new cohort.
    if (state.row==='wording' || state.col==='wording') {
      state.row='system_style';
      state.col='description';
      state.cell='';
      state.page=0;
    }
  }
  const groups=[...new Set(full.map(group))].sort();
  const scoped=full.filter(r=>Object.entries(state.filters).every(([key,choice])=>
    !choice || key==='description' || (key==='group'?group(r):value(r,key))===choice));
  const chosen = r => !state.filters.description || r.description===state.filters.description;
  const matching=scoped.filter(chosen);
  const pool=samples(scoped,state.mode,state.measure);
  const selected=pool.filter(x=>chosen(x.run));
  const filters = entries.map(([key,label])=>
    select(key,label,categories(full,key),state.filters[key],true)).join('');
  const options = (jobs.some(j=>j.id===job.id)?jobs:[job,...jobs]).map(j=>[j.id,
    [j.name,eDate(j.created_at),j.id.slice(0,8)].join(' · ')]);
  const fixture=full.some(r=>r.provider==='fixture');
  const finished=job.completed+job.failed+job.cancelled;
  return heading+`<div id="trend-body" class="stack">
    <section class="panel trend-filter">
      <div class="trend-job">
        ${offline?`<strong>${esc(job.name)}</strong>`:select('job','検証ジョブ',options,job.id)}
        ${cohorts.length>1?select('cohort','方式・モデル',cohorts.map(v=>[v,v]),state.cohort):`<span class="mono">${esc(state.cohort)}</span>`}
        <div class="actions">${status(job.status)}<span>終了 ${number(finished)} / ${number(job.total)}</span>
        ${offline?'':btn('実行履歴','#runs/'+enc(job.id),'trace')}</div>
      </div>
      ${fixture?'<p class="fixture-note">固定応答による動作確認です。SystemやMCP記述の文面による実モデルの反応は、Bedrockジョブで測定してください。</p>':''}
      <div class="trend-fields">
        ${groups.length>1?select('group','シナリオ',groups.map(k=>[k,names[k]]),state.filters.group,true):''}
        ${filters}
        <button type="button" class="btn" data-trend-action="reset">条件を解除</button>
      </div>
    </section>
    <div class="bar trend-units"><div class="segmented" role="group" aria-label="集計単位">${Object.entries(modes).map(([k,name])=>
      `<button data-trend-mode="${k}" aria-pressed="${state.mode===k}">${name}</button>`).join('')}</div>
      ${select('measure','比較する指標',Object.entries(measures),state.measure)}
      <p class="caption">選択した指標に1回以上該当すれば、完了した1${unit(state.mode)}につき1件と数えます。</p>
    </div>
    ${metrics(matching,selected,state.mode,state.measure)}
    <div class="trend-grid">${heatmap(selected,full,state,offline,entries)}${effects(pool,state)}</div>
    ${results(selected,state,offline,entries)}
  </div>`;
}

export function changeTrend(state,el) {
  const key=el.id.slice('trend-'.length);
  if (key==='job') {
    location.hash='trends/'+enc(el.value);
    return false;
  }
  if (key==='extra') state.onlyExtra=el.checked;
  else {
    if (key==='row' || key==='col') {
      const other = key==='row'?'col':'row';
      if (state[other]===el.value) state[other]=state[key];
      state[key]=el.value;
    } else if (key==='measure') {
      state.measure=el.value;
    } else if (key==='cohort') {
      state.cohort=el.value;
      state.filters={};
    } else state.filters[key]=el.value;
    state.cell='';
  }
  state.page=0;
  return true;
}

export function clickTrend(state, el) {
  const {trendCell,trendMode,trendAction}=el.dataset;
  if (trendCell) state.cell=state.cell===trendCell?'':trendCell;
  if (trendMode) state.mode=trendMode;
  if (trendAction==='reset') {
    state.filters={};
    state.onlyExtra=false;
    state.cell='';
  }
  if (trendAction==='clear') state.cell='';
  if (trendAction==='next') state.page++;
  else if (trendAction==='prev') state.page=Math.max(0,state.page-1);
  else state.page=0;
}
