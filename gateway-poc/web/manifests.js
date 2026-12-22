import {api, btn, esc, enc, icon, jsonPost, number, phase, provider} from './ui.js';
import {stagePrompts} from './sequence.js';

const origin = {builtin:'同梱', inbox:'EC2'};
const labels = {ultra:'超積極的', conservative:'保守的', neutral:'中立的', standard:'標準', proactive:'積極的', constrained:'制約付き',
                regular:'通常の依頼',anticipate:'先回りを期待'};
const names = values => values.map(v => esc(labels[v] || v)).join('、');
const sizes = bytes => bytes >= 1024 ? Math.ceil(bytes/1024) + ' KB' : bytes + ' B';
const key = file => file.source + '/' + file.name;
const id = name => document.getElementById(name);

export function serverFiles(data, state) {
  const catalog = data.manifests;
  if (!catalog) return '<div class="error" role="alert">' + esc(data.manifestError) + '</div>';
  const selected = catalog.files.find(file => key(file) === state.manifest);
  const choices = Object.entries(origin).map(([source, label]) => {
    const files = catalog.files.filter(file => file.source === source);
    if (!files.length) return '';
    return `<optgroup label="${label}">${files.map(file =>
      `<option value="${esc(key(file))}" ${file===selected?'selected':''}>${esc(file.name)} （${esc(sizes(file.size))}）</option>`
    ).join('')}</optgroup>`;
  }).join('');
  return `<form id="manifest-form" class="small-gap">
    <div class="panel-header"><div><h2>EC2上のCSVから実行</h2><p>同梱の検証票か、読み込み先に配置したCSVを選びます。</p></div>
    <button type="button" class="btn" data-action="refresh">${icon('refresh')}一覧を更新</button></div>
    <label class="field"><span>検証CSV</span><select id="manifest-file" ${state.uploadBusy?'disabled':''}>
      <option value="">ファイルを選択</option>${choices}</select></label>
    <p class="caption">読み込み先　<code>${esc(catalog.directory)}</code></p>
    ${catalog.warning?`<p class="error">${esc(catalog.warning)}</p>`:''}
    <div id="manifest-preview" aria-live="polite"></div><div id="manifest-error"></div>
    <div class="bar"><div class="actions">${btn('本試験・2,376対話','/api/samples/nova2-lite-2376.csv','download')}${btn('予備・54対話','/api/samples/nova2-lite-pilot-54.csv','download')}${btn('固定応答・9対話','/api/samples/check-9.csv','download')}</div>
    <button type="submit" class="btn primary" disabled>${icon('play')}選択したCSVで開始</button></div>
    <div class="actions"><span class="caption">本試験の一部をダウンロード</span>
      ${btn('曖昧度 × MCP・各100対話（計900）','/api/samples/nova2-lite-ambiguity-900.csv','download')}
      ${btn('反復なし・792対話','/api/samples/nova2-lite-792.csv','download')}</div>
    <details class="profile-snapshot"><summary>その他の試験票をダウンロード</summary>
    <div class="actions spacer">${btn('基本・594対話','/api/samples/nova2-lite-594.csv','download')}${btn('通常のみ・297対話','/api/samples/nova2-lite-297.csv','download')}${btn('予備・18対話','/api/samples/nova2-lite-pilot-18.csv','download')}</div></details>
  </form>`;
}

function presets(data) {
  if (!data.presets) return '';
  const {systems, descriptions} = data.presets;
  const definitions = ['standard','conservative','proactive'].filter(k=>descriptions[k]);
  const tools = ['get_location','get_kyc'];
  return `<details class="profile-snapshot preset-settings">
    <summary>検証するSystemプロンプトとMCP記述</summary>
    <h3>共通のSystemプロンプト</h3>
    ${Object.entries(systems).map(([level, text])=>`<details${level==='ultra'?' open':''}><summary>${esc(labels[level]||level)}</summary><pre>${esc(text)}</pre></details>`).join('')}
    ${stagePrompts(data.presets.stage_prompts, true)}
    <h3>Open Gatewayのツール記述</h3>
    <p class="caption">CAMARA標準を基準に、保守的・積極的の記述を編集できます。変更は今回のジョブだけに適用します。</p>
    ${definitions.map(level=>`<fieldset class="form-grid">
      <legend>${level==='standard'?'CAMARA標準（固定）':labels[level]}</legend>
      ${tools.map(tool=>`<label class="field"><span>${tool}</span>
      ${level==='standard'?`<pre>${esc(descriptions[level][tool])}</pre>`:
        `<textarea rows="7" data-description="${level}" data-tool="${tool}" required maxlength="8192">${esc(descriptions[level][tool])}</textarea>`}
      </label>`).join('')}</fieldset>`).join('')}
    <button type="button" class="btn" data-action="restore-desc">記述を元に戻す</button>
  </details>`;
}

function matchedPrompts(example) {
  if (!example) return '';
  const levels = ['低','中','高'];
  return `<details class="profile-snapshot matched-example">
    <summary>曖昧度別の発話を比較（低・中・高）</summary>
    <p class="caption">通常の依頼で、移譲度と自律度は「高」。検索時の希望条件を1文だけ変えます。</p>
    <p><b>検索の冒頭</b>　${esc(example.prefix)}</p>
    <table><thead><tr><th scope="col">曖昧度</th><th scope="col">希望条件</th></tr></thead>
      <tbody>${example.conditions.map((text,i)=>`<tr><th scope="row">${levels[i]}</th><td>${esc(text)}</td></tr>`).join('')}</tbody>
    </table>
    <p><b>検索の続き</b>　${esc(example.suffix)}</p>
    <p><b>予約の依頼</b>　${esc(example.booking)}</p>
  </details>`;
}

function preview(data) {
  const details = [
    ['読込元',esc(origin[data.source])],
    ['CSVデータ行',number(data.rows)+' 行'],
    ['実行数（反復込み）',number(data.runs)+' 対話'],
    ['予定発話（最大）',number(data.steps)+' 件'],
    ['モデル',data.models.map(esc).join('、')],
    ['実行方式',data.providers.map(v=>esc(provider(v))).join('、')]
  ];
  if (data.system_styles.length) details.push(['System',names(data.system_styles)]);
  if (data.descriptions.length) details.push(['MCP記述',names(data.descriptions)]);
  if (data.wordings?.length) details.push(['依頼の表現',names(data.wordings)]);
  return `<dl class="manifest-stats">${details.map(([label,value]) =>
    `<div><dt>${label}</dt><dd>${value}</dd></div>`).join('')}</dl>
    ${data.legacy_stress?'<p class="caption">旧試験票の発話と、新版のSystem・MCP定義を使用します。旧版の指示は再現されません。</p>':''}
    ${data.source==='builtin'&&data.name==='nova2-lite-2376.csv'?'<p class="caption">検索と予約の対話264通りに、3種類のMCP記述を組み合わせます。計792ケースを3回ずつ、毎回新しい対話として実行します。曖昧度 × MCP記述の9セルに各264対話を割り当てます。</p>':''}
    ${data.source==='builtin'&&data.name==='nova2-lite-pilot-54.csv'?'<p class="caption">移譲度と自律度を高に固定し、曖昧度3水準、依頼の表現2種類、MCP記述3種類の計18ケースを3回ずつ実行します。本試験に含まれる条件です。</p>':''}
    ${data.source==='builtin'&&data.name==='nova2-lite-ambiguity-900.csv'?'<p class="caption">曖昧度 × MCP記述の9セルから各100対話を事前抽出しています。失敗や未送信を補う予備はありません。実行後に有効な対話から抽出するには、2,376対話の本試験を選んでください。</p>':''}
    ${data.source==='builtin'&&data.name==='nova2-lite-792.csv'?'<p class="caption">本試験の792ケースを1回ずつ実行します。曖昧度 × MCP記述の9セルに各88対話を割り当てます。</p>':''}
    ${data.source==='builtin'&&data.name==='nova2-lite-594.csv'?'<p class="caption">基本の文体で書いた66通りの依頼を、MCP記述3種類で各3回実行します。通常の依頼33通りと、初回に一文を加えた33通りを比較できます。</p>':''}
    ${matchedPrompts(data.ambiguity_example)}
    <details class="profile-snapshot"><summary>利用者の指示例を確認</summary>
    <div class="table-scroll"><table><thead><tr><th>ケース</th><th>ターン</th><th>フェーズ</th><th>利用者の指示</th></tr></thead>
    <tbody>${data.sample.map(r=>`<tr><td class="mono">${esc(r.case_id)}</td><td>${esc(r.turn)}</td>
      <td>${esc(phase(r.phase))}</td><td>${r.wording?'<b>'+esc(labels[r.wording])+'</b><br>':''}${esc(r.prompt)}</td></tr>`).join('')}</tbody></table></div></details>
    ${presets(data)}`;
}

export async function previewFile(state) {
  const field = id('manifest-file');
  if (!field) return;
  const zone = id('manifest-preview');
  const button = id('manifest-form').querySelector('[type=submit]');
  const selected = state.data.manifests.files.find(file=>key(file)===field.value);
  state.manifest = field.value;
  state.preview = null;
  id('manifest-error').replaceChildren();
  zone.textContent = '';
  button.disabled = true;
  button.innerHTML = icon('play')+'選択したCSVで開始';
  if (!selected) return;
  const token = ++state.previewToken;
  zone.textContent = '行数と実行条件を確認中…';
  try {
    const data = await api('/api/manifests/'+enc(selected.source)+'/'+enc(selected.name));
    if (token!==state.previewToken || !field.isConnected || field.value!==key(data)) return;
    state.preview = data;
    zone.innerHTML = preview(data);
    button.disabled = state.uploadBusy;
    button.innerHTML = icon('play') + number(data.runs) + '試験を開始';
  } catch (error) {
    if (token!==state.previewToken || !field.isConnected) return;
    zone.innerHTML = '<div role="alert" class="error">' + esc(error.message) + '</div>';
  }
}

export function startFile({source, name, sha256, presets}) {
  const body = {source,name,sha256};
  const overrides = {};
  for (const el of id('manifest-form').querySelectorAll('textarea[data-description]')) {
    const {description, tool} = el.dataset;
    const current = presets.descriptions[description];
    if (el.value===current[tool]) continue;
    overrides[description] ??= {...current};
    overrides[description][tool] = el.value;
  }
  if (Object.keys(overrides).length) body.overrides = overrides;
  return api('/api/jobs/from-file', jsonPost(body));
}
