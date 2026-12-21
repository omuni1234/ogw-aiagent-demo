const paths = {
  grid:'<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  chat:'<path d="M21 11a8 8 0 0 1-8 8H8l-5 3v-6a8 8 0 0 1 6-13h4a8 8 0 0 1 8 8Z"/><path d="M8 9h8M8 13h5"/>',
  layers:'<path d="m3 8 9-5 9 5-9 5zM3 12l9 5 9-5M3 16l9 5 9-5"/>',
  trace:'<path d="M7 5v12a2 2 0 0 0 2 2h7M7 11h8"/><circle cx="7" cy="4" r="2"/><circle cx="17" cy="11" r="2"/><circle cx="18" cy="19" r="2"/>',
  settings:'<path d="M3 7h9m4 0h5M3 17h3m4 0h11"/><circle cx="14" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
  menu:'<path d="M3 6h18M3 12h18M3 18h18"/>', arrow:'<path d="M4 12h15m-6-6 6 6-6 6"/>',
  file:'<path d="M6 21V3h8l5 5v13zM14 3v6h5M9 13h6m-6 4h6"/>',
  download:'<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>', play:'<path d="m7 4 13 8-13 8z"/>',
  upload:'<path d="M12 16V3m-5 5 5-5 5 5M3 16v5h18v-5"/>', refresh:'<path d="M20 9a8 8 0 1 0 0 7M20 3v6h-6"/>',
  plus:'<path d="M12 4v16M4 12h16"/>', counts:'<path d="M4 20V9m7 11V4m8 16v-8"/>',
  alert:'<path d="m12 3 10 17H2zM12 9v4m0 3v1"/>', missing:'<circle cx="12" cy="12" r="9"/><path d="M7 12h10"/>',
  cpu:'<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4m6-4v4M9 18v4m6-4v4M2 9h4m-4 6h4m12-6h4m-4 6h4"/>',
  plug:'<path d="M7 4v5m7-5v5M4 9h14a6 6 0 0 1-6 6h-2a6 6 0 0 1-6-6zm7 6v3a3 3 0 0 0 6 0"/>',
  server:'<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h1m-1 11h1"/>',
  send:'<path d="m21 3-7 18-4-8-8-4zM10 13l11-10"/>'
};
export function icon(key) {
  return '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">'+(paths[key] || '')+'</svg>';
}
export function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
export function enc(value) { return encodeURIComponent(String(value)); }
export function fmtDate(value, seconds=false) {
  if (!value) return '—';
  const date=new Date(value);
  if (Number.isNaN(date.valueOf())) return String(value);
  return date.toLocaleString('ja-JP',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',...(seconds?{second:'2-digit'}:{})});
}
export const eDate=(value,seconds=false)=>esc(fmtDate(value,seconds));
export function badge(text,cls='') {return '<span class="badge '+cls+'">'+esc(text)+'</span>'}
const statusMap={skipped:['未送信・条件不一致','warn'],completed:['完了','good'],done:['完了','good'],success:['成功','good'],ok:['正常','good'],down:['応答なし','bad'],queued:['待機中',''],pending:['待機中',''],running:['実行中','active'],active:['対話中','active'],ready:['準備完了','good'],open:['対話中','active'],created:['作成済み',''],failed:['失敗','bad'],error:['エラー','bad'],interrupted:['中断','warn'],partial:['一部失敗','warn'],cancelled:['取消済み','warn']};
export function status(value){const [text,cls]=statusMap[value]||[value||'不明',''];return badge(text,cls)}
export function provider(value){return ({bedrock:'Bedrock',fixture:'固定応答'})[value]||String(value||'—')}
export function description(value){return ({standard:'標準',constrained:'制約付き',conservative:'保守的',proactive:'積極的'})[value]||String(value||'—')}
export function phase(value){return ({search:'検索',booking:'予約',combined:'検索・予約'})[value]||String(value||'—')}
export function empty(message,ic='trace'){return '<div class="empty">'+icon(ic)+'<div>'+esc(message)+'</div></div>'}
export const number=value=>new Intl.NumberFormat('ja-JP').format(Number(value)||0);
export const percent=(n,d)=>d ? (100*n/d).toLocaleString('ja-JP',{maximumFractionDigits:1})+'%' : '—';
export function chips(tools,cls=''){return tools?.length ? tools.map(t=>'<span class="chip '+cls+'">'+esc(t)+'</span>').join('') : '<span class="muted">なし</span>'}
export function countBox(label,count,unit,note,ic){return '<article class="metric"><div class="label">'+esc(label)+'</div><span class="metric-icon">'+icon(ic)+'</span><div class="count">'+esc(count)+'<small>'+esc(unit)+'</small></div><span class="caption">'+esc(note)+'</span></article>'}
export function title(text,caption='',actions=''){return '<div class="head"><div><h1>'+esc(text)+'</h1>'+(caption?'<p>'+esc(caption)+'</p>':'')+'</div><div class="actions">'+actions+'</div></div>'}
export function btn(text,href,ic,primary=false){return '<a class="btn'+(primary?' primary':'')+'" href="'+esc(href)+'">'+icon(ic)+esc(text)+'</a>'}
export function refresh(){return '<button type="button" class="btn" data-action="refresh">'+icon('refresh')+'更新</button>'}
export function infoRows(rows){return '<dl class="line-items">'+rows.map(([k,v])=>'<div><dt>'+esc(k)+'</dt><dd>'+v+'</dd></div>').join('')+'</dl>'}
export function runLink(r){
  const name=r.case_id|| (r.source==='chat'?'対話デモ':'CSV検証');
  return '<a href="#run/'+enc(r.id)+'">'+esc(name)+'</a><small class="mono">'+esc(String(r.id).slice(0,12))+'</small>';
}
export async function api(path,options={}) {
  const response=await fetch(path,{cache:'no-store',...options});
  const contentType=response.headers.get('content-type')||'';
  const body=contentType.includes('json')?await response.json():await response.text();
  if (!response.ok) {
    let detail=body?.detail||body||response.statusText;
    if(typeof detail==='object') detail=JSON.stringify(detail,null,2);
    const err=new Error('HTTP '+response.status+' · '+String(detail).slice(0,2400));
    err.status=response.status; throw err;
  }
  return body;
}
export const jsonPost=data=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
