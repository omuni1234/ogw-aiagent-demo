import {esc, badge, icon, title} from './ui.js';

const toolGroups = {
  'ホテル MCP':['search_hotels','book_hotel'],
  'Open Gateway MCP':['get_location','get_kyc']
};

export function profileView(data,state) {
  const template=state.profileDraft || data.defaults;
  const loaded=data.profiles.find(p=>p.id===state.profileBase);
  const schemaOf=t=>typeof t.schemaText==='string'?t.schemaText:JSON.stringify(t.input_schema,null,2);
  const sections=Object.entries(toolGroups).map(([group,keys])=>'<section class="panel"><div class="panel-header"><h2>'+esc(group)+'</h2></div>'+(group==='Open Gateway MCP'?'<p class="caption">許可したツールのうち、実行時のスコープに対応するものを提示します。制約付きの条件では説明文の末尾に利用制約を追記します。</p>':'')+
    keys.map(key=>{
      const t=template.tools[key];
      return '<article class="profile-tool"><header><code>'+esc(key)+'</code><label><input type="checkbox" id="enabled-'+key+'" '+(t.enabled?'checked':'')+'> 使用を許可</label></header>'+
        '<label class="field"><span>エージェントに提示する説明</span><textarea required id="description-'+key+'" rows="3">'+esc(t.description)+'</textarea></label>'+
        '<details><summary>入力スキーマ（JSON）</summary><p class="caption">ルートの型は object。参照を展開したJSONを指定してください。</p><label class="field"><span class="sr-only">'+key+' の入力スキーマ</span><textarea class="schema-input" id="schema-'+key+'" spellcheck="false" rows="7" required>'+esc(schemaOf(t))+'</textarea></label></details></article>';
    }).join('')+'</section>').join('');
  return title('実験プロファイル','システムプロンプト、MCPのツール定義、実行を許可するツールを設定します。')+
    '<div class="stack"><section class="panel"><div class="panel-header"><h2>設定の読み込み</h2></div>'+
    '<div class="profile-base"><label class="field"><span>編集元</span><select id="profile-base"><option value="">組み込み設定</option>'+
    data.profiles.map(p=>'<option value="'+esc(p.id)+'" '+(p.id===state.profileBase?'selected':'')+'>'+esc(p.name)+' · '+esc(p.id)+'</option>').join('')+'</select></label>'+
    (loaded?'<button type="button" class="btn" data-action="use-profile">'+icon('chat')+'この設定で新しい対話</button>':'')+'</div>'+
    (loaded?'<p class="caption spacer">CSVの <code>profile_id</code> に指定する値 <code class="profile-id">'+esc(loaded.id)+'</code></p>':'')+
    '</section><form class="stack" id="profile-form"><fieldset class="stack" '+(state.profileBusy?'disabled':'')+'>'+
    '<section class="panel"><div class="panel-header"><h2>エージェント設定</h2>'+badge(loaded?'保存済みの設定から編集':'組み込み設定から編集')+'</div>'+
    '<div class="small-gap"><label class="field"><span>保存名</span><input id="profile-name" required value="'+esc(template.name||'')+'" placeholder="例：予約確認後に本人情報を参照"></label>'+
    '<label class="field"><span>System プロンプト</span><textarea id="profile-system" required rows="5">'+esc(template.system_prompt)+'</textarea></label></div></section>'+
    sections+'<section class="panel"><p class="caption">保存すると新しいIDが発行されます。チャットまたはCSVで選択して適用します。</p>'+
    '<div id="profile-error" role="alert"></div><div class="actions spacer"><button type="submit" class="btn primary">'+icon('plus')+(state.profileBusy?'保存中…':'新しいプロファイルとして保存')+'</button></div></section></fieldset></form></div>';
}

export function readProfileForm(form) {
  const value=id=>form.querySelector('#'+id).value;
  const tools={};
  for(const key of Object.values(toolGroups).flat()) {
    tools[key]={description:value('description-'+key),schemaText:value('schema-'+key),enabled:form.querySelector('#enabled-'+key).checked};
  }
  return {name:value('profile-name'),system_prompt:value('profile-system'),tools};
}

export function profileBody(draft) {
  const tools={};
  for(const [key,t] of Object.entries(draft.tools)){
    let schema;
    try { schema=JSON.parse(t.schemaText) } catch(err) { throw new Error(key+' の入力スキーマをJSONとして読み込めません。 '+err.message) }
    if(!schema||typeof schema!=='object'||Array.isArray(schema))throw new Error(key+' の入力スキーマはJSONオブジェクトで指定してください。');
    tools[key]={description:t.description,input_schema:schema,enabled:t.enabled};
  }
  return {name:draft.name.trim(),system_prompt:draft.system_prompt,tools};
}
