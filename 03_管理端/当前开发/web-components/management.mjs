/* 第一周样式兼容组件；接口齐全后接入统一 Web，不改变现有演示入口。
 * 详情展示责任：周佳怡。统计与导出责任：王阳。本次为自动化协助补齐，待复核。
 */
import {displayPinyin} from '../web/pinyin.mjs';

export const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const isHan = c => /[\u3400-\u9fff\u{20000}-\u{323af}]/u.test(c);
const names = {tone:'声调偏误',substitution:'声韵母误读',omission:'漏读',insertion:'增读'};

export function detailView(record) {
  const question = record.question_snapshot ?? {display_text:record.text, tokens:record.pinyin?.map((py,i)=>({c:[...(record.text??'')][i],py}))};
  const text = [...(question.display_text ?? '')], tokens = question.tokens ?? [];
  const diagnosis = record.diagnosis;
  const available = record.diagnosis_available ?? Boolean(diagnosis);
  const state = !available ? 'unavailable' : diagnosis?.status === 'done' ? 'completed' : diagnosis?.status;
  let message = {unavailable:'暂无诊断结果',pending:'等待检测',processing:'正在检测',failed:'检测失败，请稍后重试'}[state];
  const errors = state === 'completed' && Array.isArray(diagnosis?.errors) ? diagnosis.errors : [];
  let invalid = tokens.length !== text.filter(isHan).length || tokens.some((t,i)=>t.c !== text.filter(isHan)[i]);
  invalid ||= state === 'completed' && !Array.isArray(diagnosis?.errors);
  invalid ||= errors.some(e => !e || !Object.hasOwn(names,e.type) ||
    !Number.isInteger(e[e.type === 'insertion' ? 'boundary_index' : 'char_index']) ||
    e[e.type === 'insertion' ? 'boundary_index' : 'char_index'] < 0 ||
    e[e.type === 'insertion' ? 'boundary_index' : 'char_index'] >= tokens.length+(e.type === 'insertion'?1:0));
  if (!message) message = state === 'completed' ? (errors.length ? `检测到 ${errors.length} 处偏误` : '本次模型未检出偏误') : '诊断状态未知';
  if (invalid) message = '标注位置或题目快照不一致，请核查数据';
  const safeErrors = invalid ? [] : errors;
  let index=0, html='';
  const inserts = boundary => safeErrors.filter(e=>e.type==='insertion' && e.boundary_index===boundary)
    .map(e=>`<span class="insertion">增读<br>${escapeHtml(displayPinyin(e.actual))}</span>`).join('');
  for (const char of text) {
    if (!isHan(char)) {html += `<span class="punctuation">${escapeHtml(char)}</span>`; continue;}
    html += inserts(index);
    const found = safeErrors.filter(e=>e.type!=='insertion' && e.char_index===index);
    html += `<div class="char ${found[0]?.type??''}"><small>${escapeHtml(displayPinyin(tokens[index]?.display_py??tokens[index]?.py))}</small><b>${escapeHtml(char)}</b>${found.map(e=>`<small>${names[e.type]}<br>${escapeHtml(e.actual==null?'未读出':displayPinyin(e.actual))}</small>`).join('')}</div>`;
    index++;
  }
  html += inserts(index);
  return {state, invalid, message, html:`<p role="status">${escapeHtml(message)}</p><div class="phonetics">${html}</div>`};
}

export function evidenceView(diagnosis) {
  if(!diagnosis) return '';
  const kinds={asr_text_proxy:'ASR 文字代理',acoustic:'声学模型输出',acoustic_model:'声学模型输出',
    acoustic_f0:'基频轨迹分析',manual_hypothesis:'人工假设',synthetic_fixture:'构造的界面测试数据'};
  const chunks=[];
  if(diagnosis.evidence_kind) {
    chunks.push(`<p>证据来源：${escapeHtml(kinds[diagnosis.evidence_kind]??'来源未说明')}</p>`);
    if(diagnosis.evidence_kind==='asr_text_proxy') chunks.push('<p class="notice">ASR 文字识别结果可用于辅助定位，不能单独证明声韵母或声调正确。</p>');
  }
  if(typeof diagnosis.model_version==='string') chunks.push(`<p class="muted">模型版本：${escapeHtml(diagnosis.model_version)}</p>`);
  if(typeof diagnosis.recognized_text==='string') chunks.push(`<h3>识别文本</h3><p>${escapeHtml(diagnosis.recognized_text||'未识别出文本')}</p>`);
  const tones=Array.isArray(diagnosis.tone_evidence)?diagnosis.tone_evidence:[];
  if(tones.length) chunks.push(`<h3>声调证据</h3><div class="scroll-table"><table><thead><tr><th>汉字位置</th><th>参考 / 检测声调</th><th>置信度</th><th>音频区间</th><th>说明</th></tr></thead><tbody>${tones.map(t=>`<tr><td>${Number.isInteger(t.char_index)?t.char_index+1:'—'}</td><td>${escapeHtml(displayPinyin(t.expected))} / ${['1','2','3','4','5'].includes(String(t.detected))?escapeHtml(t.detected)+' 声':'未判定'}</td><td>${Number.isFinite(t.confidence)?(t.confidence*100).toFixed(0)+'%':'—'}</td><td>${Number.isFinite(t.start_ms)&&Number.isFinite(t.end_ms)?`${(t.start_ms/1000).toFixed(2)}–${(t.end_ms/1000).toFixed(2)} 秒`:'—'}</td><td>${escapeHtml(t.reason??'')}</td></tr>`).join('')}</tbody></table></div><p class="muted">位置按汉字从第 1 个开始显示，标点不计；置信度来自算法输出，不等于整体准确率。</p>`);
  const details=Array.isArray(diagnosis.errors)?diagnosis.errors.filter(x=>typeof x.detail==='string'||x.fine_type):[];
  if(details.length) chunks.push(`<h3>偏误说明</h3><ul>${details.map(x=>`<li>${escapeHtml(names[x.type]??'偏误')} · ${escapeHtml(x.fine_type??'')}：${escapeHtml(x.detail??'')}</li>`).join('')}</ul>`);
  const limitations=Array.isArray(diagnosis.limitations)?diagnosis.limitations.filter(x=>typeof x==='string'):[];
  if(limitations.length) chunks.push(`<h3>模型适用范围与限制</h3><ul>${limitations.map(x=>`<li>${escapeHtml(x)}</li>`).join('')}</ul>`);
  return chunks.length?`<details class="evidence"><summary>模型证据与限制</summary>${chunks.join('')}</details>`:'';
}

export function statisticsView(stats, coverage=stats.coverage) {
  const metrics = [['已导入说话人', stats.known_active_speakers], ['学生注册总数', stats.registered_user_total ?? '待接通'],
    ['有效录音', stats.recording_count], ['采集总缺口', stats.total_gap ?? '目标待确认']];
  return {
    metrics:metrics.map(([label,value])=>`<div class="metric"><div class="label">${label}</div><strong>${escapeHtml(value)}</strong></div>`).join(''),
    coverage:`<div class="panel"><table><thead><tr><th>题目</th><th>录音 / 目标</th><th>独立说话人</th><th>缺口</th></tr></thead><tbody>${coverage.items.map(q=>`<tr><td>${escapeHtml(q.question_id)}</td><td>${q.recording_count} / ${q.target_recordings??'未确认'}</td><td>${q.unique_speaker_count}</td><td>${q.gap??'未确认'}</td></tr>`).join('')}</tbody></table></div>`
  };
}

export class ManagementClient {
  constructor(fetcher=(...args)=>globalThis.fetch(...args)) {this.fetcher=fetcher;}
  async request(path,{method='GET',body,token}={}) {
    const headers={};
    if (token) headers.Authorization=`Bearer ${token}`;
    if (body !== undefined) headers['Content-Type']='application/json';
    if (!['GET','HEAD'].includes(method) && path.startsWith('/api/v1/admin/')) headers['Idempotency-Key']=crypto.randomUUID();
    const response=await this.fetcher(path,{method,headers,credentials:'same-origin',body:body===undefined?undefined:JSON.stringify(body)});
    if (!response.ok) {
      let data; try {data=await response.json();} catch {data={};}
      const error=new Error(response.status===401?'登录已过期，请重新登录':response.status===403?'当前身份无此权限':data.error??data.detail??`请求失败 ${response.status}`);
      error.status=response.status;
      throw error;
    }
    return response;
  }
  async login(token) {return (await this.request('/api/session',{method:'POST',token})).json();}
  async list(kind,params={}) {
    if (!['speakers','questions','recordings'].includes(kind)) throw new Error('未知数据类型');
    return (await this.request(`/api/v1/admin/${kind}?${new URLSearchParams(params)}`)).json();
  }
  async statistics() {return (await this.request('/api/v1/admin/statistics')).json();}
  async exportData(level) {
    const response=await this.request('/api/v1/admin/export'+(level==null?'':`?level=${encodeURIComponent(level)}`));
    return response.blob();
  }
}
