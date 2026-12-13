import { TYPES, CHAR_TYPES, describe, annotationFromForm, reviewComplete } from './core.mjs';
const $ = id => document.getElementById(id);
const base = window.ANNOTATION_API_BASE || new URLSearchParams(location.search).get('api') || '';
const state = { token: window.ANNOTATION_API_BASE ? '' : (sessionStorage.getItem('proposition_service_token') || ''), task: null,
  annotations: [], decisions: {}, dirty: false, busy: false, editing: null, proposal: null,
  offset: 0, total: 0, audioURL: null, saveAttempt: null, audioAbort: null };
const statusName = { pending: '未标注', draft: '草稿', confirmed: '已确认金标' };
const decisionName = { accepted: '已确认', corrected: '已修正', rejected: '已驳回' };
function message(text, error = false) { $('message').textContent = text; $('message').className = error ? 'error' : ''; }
function dirty(value = true) { state.dirty = value; $('dirty').textContent = value ? '有未保存修改' : '当前内容已与服务器同步'; }
async function api(path, options = {}) {
  const headers = { ...options.headers };
  if (state.token && !window.ANNOTATION_API_BASE) headers.Authorization = `Bearer ${state.token}`;
  const res = await fetch(base + path, { ...options, headers, credentials: 'same-origin', cache: 'no-store' });
  if (!res.ok) {
    let data; try { data = await res.json(); } catch { data = {}; }
    const detail = data.detail || data.error || `HTTP ${res.status}`;
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return res;
}
async function json(path, options = {}) { return (await api(path, options)).json(); }
async function run(fn) {
  if (state.busy) return;
  state.busy = true; document.body.classList.add('busy');
  try { await fn(); } catch (e) { message(e.message || '请求失败，编辑内容仍保留在当前页面', true); }
  finally { state.busy = false; document.body.classList.remove('busy'); }
}
function button(text, action, disabled = false) {
  const el = document.createElement('button'); el.type = 'button'; el.textContent = text;
  el.disabled = disabled; el.onclick = () => { if (!state.busy) action(); }; return el;
}
function leaveAllowed() {
  return !(state.dirty || state.editing || state.proposal || $('note').value || $('actual').value)
    || confirm('当前录音有未保存或未应用的编辑。确定放弃并切换吗？');
}
async function list() {
  const params = new URLSearchParams({ offset: state.offset, limit: 20 });
  if ($('filter').value) params.set('status', $('filter').value);
  if ($('search').value.trim()) params.set('recording_id', $('search').value.trim());
  const data = await json('/api/annotations/tasks?' + params); state.total = data.total;
  $('total').textContent = `(${data.total})`; $('task-list').replaceChildren();
  for (const task of data.items) {
    const el = button(task.recording_id, () => run(async () => {
      if (leaveAllowed()) await load(task.id);
    }));
    el.className = 'task-button' + (task.id === state.task?.id ? ' active' : '');
    const info = document.createElement('small');
    info.textContent = `${task.speaker_id} · ${statusName[task.status]} · ${task.question_snapshot.question_id}`;
    el.append(info); $('task-list').append(el);
  }
  if (!data.items.length) $('task-list').textContent = '此范围暂无任务。请先由管理端同步真实录音。';
  $('page').textContent = data.total ? `${state.offset + 1}–${state.offset + data.items.length}` : '0';
  $('prev-page').disabled = state.offset === 0; $('next-page').disabled = state.offset + 20 >= data.total;
  return data;
}
function clearEditor() {
  state.editing = null; state.proposal = null; $('edit-title').textContent = '添加偏误';
  $('actual').value = ''; $('note').value = ''; $('count').value = '2'; $('duration').value = '';
  positions();
}
function positions(selected = null) {
  const type = $('type').value, chars = state.task?.characters || [];
  const isChar = CHAR_TYPES.has(type); $('position').replaceChildren();
  const placeholder = new Option('请点击题面或选择位置', ''); $('position').append(placeholder);
  for (let i = 0; i < chars.length + (isChar ? 0 : 1); i++) {
    const text = isChar ? `第 ${i + 1} 字：${chars[i]}` : i === 0 ? '句首' : i === chars.length ? '句尾' : `${chars[i - 1]} | ${chars[i]}`;
    $('position').append(new Option(text, String(i)));
  }
  $('position').value = selected === null ? '' : String(selected);
  $('actual-label').hidden = !['substitution', 'tone', 'insertion', 'filler'].includes(type);
  $('count-label').hidden = type !== 'repetition'; $('duration-label').hidden = type !== 'pause';
}
function sentence() {
  const root = $('sentence'); root.replaceChildren(); if (!state.task) return;
  const chars = state.task.characters, tokens = state.task.question_snapshot.tokens;
  for (let i = 0; i <= chars.length; i++) {
    const boundary = button('|', () => selectPosition(false, i)); boundary.className = 'boundary';
    boundary.title = i === 0 ? '句首' : i === chars.length ? '句尾' : `第 ${i} 字之后`;
    boundary.setAttribute('aria-label', boundary.title); mark(boundary, false, i); root.append(boundary);
    if (i < chars.length) {
      const el = button(chars[i], () => selectPosition(true, i)); el.className = 'char';
      const py = document.createElement('small'); py.textContent = tokens[i]?.display_py || tokens[i]?.py || '';
      el.prepend(py); el.title = `第 ${i + 1} 字 ${chars[i]}`; mark(el, true, i); root.append(el);
    }
  }
}
function mark(el, isChar, i) {
  const key = isChar ? 'char_index' : 'boundary_index';
  if (state.task.prelabels.some(p => p.annotation?.[key] === i && !state.decisions[p.id])) el.classList.add('machine-mark');
  if (state.annotations.some(a => a[key] === i)) el.classList.add('gold-mark');
  if (CHAR_TYPES.has($('type').value) === isChar && $('position').value === String(i)) el.classList.add('selected');
}
function selectPosition(isChar, i) {
  if (CHAR_TYPES.has($('type').value) !== isChar) {
    $('type').value = isChar ? 'substitution' : 'insertion'; positions();
  }
  $('position').value = String(i); sentence();
}
function edit(annotation, proposal = null) {
  state.editing = annotation.id; state.proposal = proposal;
  $('edit-title').textContent = proposal ? '修正机器预标' : '编辑偏误';
  $('type').value = annotation.type; positions(annotation.char_index ?? annotation.boundary_index);
  $('actual').value = annotation.actual || ''; $('note').value = annotation.note || '';
  $('count').value = annotation.count ?? 2; $('duration').value = annotation.duration_ms ?? '';
  sentence(); $('type').focus();
}
function renderAnnotations() {
  $('prelabels').replaceChildren(); $('annotations').replaceChildren(); if (!state.task) return;
  for (const p of state.task.prelabels) {
    const entry = document.createElement('div'); entry.className = 'entry machine';
    const text = document.createElement('p');
    text.textContent = p.annotation ? describe(p.annotation, state.task.characters) : p.validation_error + '：' + JSON.stringify(p.raw);
    entry.append(text);
    const decision = document.createElement('p'); decision.className = 'decision';
    decision.textContent = decisionName[state.decisions[p.id]] || '待复核'; entry.append(decision);
    entry.append(button('确认', () => {
      state.annotations = state.annotations.filter(a => a.source_prelabel_id !== p.id);
      state.annotations.push(structuredClone(p.annotation)); state.decisions[p.id] = 'accepted'; dirty(); renderAnnotations();
    }, !p.annotation));
    entry.append(button('修正', () => {
      const value = state.annotations.find(a => a.source_prelabel_id === p.id) || p.annotation || {
        id: p.id, type: 'substitution', char_index: 0, actual: '', note: '', source_prelabel_id: p.id };
      edit(value, p.id);
    }));
    entry.append(button('驳回', () => {
      state.annotations = state.annotations.filter(a => a.source_prelabel_id !== p.id);
      state.decisions[p.id] = 'rejected'; dirty(); renderAnnotations();
    })); $('prelabels').append(entry);
  }
  if (!state.task.prelabels.length) $('prelabels').textContent = '无机器偏误项。请结合处理状态与回听结果人工标注。';
  for (const a of state.annotations) {
    const entry = document.createElement('div'); entry.className = 'entry';
    const text = document.createElement('p'); text.textContent = describe(a, state.task.characters); entry.append(text);
    entry.append(button('编辑', () => edit(a, a.source_prelabel_id)));
    entry.append(button('删除', () => {
      state.annotations = state.annotations.filter(x => x.id !== a.id);
      if (a.source_prelabel_id) state.decisions[a.source_prelabel_id] = 'rejected';
      if (state.editing === a.id) clearEditor(); dirty(); renderAnnotations();
    })); $('annotations').append(entry);
  }
  if (!state.annotations.length) $('annotations').textContent = '尚无人工偏误项。';
  sentence();
}
async function load(id) {
  const task = (await json('/api/annotations/tasks/' + encodeURIComponent(id))).item;
  state.audioAbort?.abort(); state.audioAbort = new AbortController();
  if (state.audioURL) URL.revokeObjectURL(state.audioURL); state.audioURL = null;
  $('audio').removeAttribute('src'); $('audio').load();
  state.task = task; state.annotations = structuredClone(task.gold?.annotations || []);
  state.decisions = { ...(task.gold?.machine_decisions || {}) };
  if (task.gold && JSON.stringify(task.gold.machine_at_review) !== JSON.stringify(task.machine)) {
    // New machine results must never be silently treated as previously reviewed.
    state.decisions = {}; state.annotations.forEach(a => { a.source_prelabel_id = null; });
    message('机器预标已更新，原金标仍保留。再次确认时请复核最新预标。');
  } else message('已载入录音。请回听并逐条复核预标。');
  $('recording-title').textContent = task.recording_id;
  $('task-status').textContent = `${statusName[task.status]} · v${task.version}`;
  $('metadata').textContent = `来源 ${task.source_id} · 说话人 ${task.speaker_id} · ${task.recorded_at || '时间未提供'} · ${task.device || '设备未提供'}`;
  $('snapshot').textContent = `题号 ${task.question_snapshot.question_id} · 题面版本 ${task.question_snapshot.question_version} · 内容摘要 ${task.question_snapshot.content_revision}`;
  $('full-text').textContent = task.question_snapshot.display_text;
  $('machine-status').textContent = `${task.machine.status} · ${task.machine.model_version || '模型未提供'}`;
  $('gold-note').value = task.gold?.note || ''; $('no-errors').checked = task.gold?.confirmed_no_errors || false;
  if (task.gold?.annotator) $('annotator').value = task.gold.annotator;
  clearEditor(); dirty(false); renderAnnotations(); await list();
  $('audio-status').textContent = '正在读取授权音频…';
  const abort = state.audioAbort;
  try {
    const res = await api(`/api/annotations/tasks/${id}/audio`, { signal: abort.signal });
    const blob = await res.blob(); if (abort.signal.aborted) return;
    state.audioURL = URL.createObjectURL(blob); $('audio').src = state.audioURL;
    $('audio-status').textContent = '音频已加载，可播放及拖动回听。';
  } catch (e) { if (!abort.signal.aborted) $('audio-status').textContent = '音频不可用：' + e.message; }
}
async function save(status) {
  if (!state.task) throw new Error('请先选择录音');
  if (state.editing || state.proposal || $('note').value || $('actual').value) throw new Error('请先应用或取消右侧正在编辑的偏误');
  if (!$('annotator').value.trim()) throw new Error('请填写标注人员');
  if (status === 'confirmed') {
    const error = reviewComplete(state.task.prelabels, state.decisions, state.annotations, $('no-errors').checked);
    if (error) throw new Error(error);
  }
  const body = JSON.stringify({ expected_version: state.task.version, status, annotator: $('annotator').value.trim(),
    annotations: state.annotations, machine_decisions: state.decisions, confirmed_no_errors: $('no-errors').checked, note: $('gold-note').value });
  if (state.saveAttempt?.body !== body) state.saveAttempt = { body, key: crypto.randomUUID() };
  const result = await json(`/api/annotations/tasks/${state.task.id}/gold`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': state.saveAttempt.key }, body });
  state.saveAttempt = null; dirty(false); await load(result.item.id);
  message(status === 'confirmed' ? '人工金标已确认并保存，管理端可读取。' : '草稿已保存，仍在未完成任务中。');
}
async function download(one = false) {
  if (one && !state.task) throw new Error('请先选择录音');
  const res = await api('/api/annotations/export' + (one ? '?task_id=' + state.task.id : ''));
  const url = URL.createObjectURL(await res.blob()); const link = document.createElement('a');
  link.href = url; link.download = one ? `gold-${state.task.id}.json` : 'human-gold.json'; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
for (const [key, name] of Object.entries(TYPES)) $('type').append(new Option(name, key));
$('token').value = state.token;
if (new URLSearchParams(location.search).get('view') === 'records') $('filter').value = 'confirmed';
if (window.ANNOTATION_API_BASE) { $('token-label').hidden = true; $('mode').textContent = '通过管理端授权会话访问'; }
$('annotator').addEventListener('input', () => { if (state.task) dirty(); });
$('type').onchange = () => { positions(); sentence(); };
$('position').onchange = sentence;
$('cancel-edit').onclick = () => { clearEditor(); sentence(); };
$('annotation-form').onsubmit = event => {
  event.preventDefault(); if (state.busy || !state.task) return;
  try {
    const a = annotationFromForm({ type: $('type').value, position: $('position').value,
      actual: $('actual').value, note: $('note').value, count: $('count').value, duration_ms: $('duration').value },
    state.editing || crypto.randomUUID(), state.proposal);
    state.annotations = state.annotations.filter(x => x.id !== a.id); state.annotations.push(a);
    if (state.proposal) state.decisions[state.proposal] = 'corrected';
    $('no-errors').checked = false; clearEditor(); dirty(); renderAnnotations(); message('已应用，请保存草稿或确认金标。');
  } catch (e) { message(e.message, true); }
};
$('gold-note').oninput = () => dirty(); $('no-errors').onchange = () => dirty();
$('connect').onclick = () => run(async () => {
  state.token = $('token').value.trim(); sessionStorage.setItem('proposition_service_token', state.token);
  const data = await list(); message(`已连接，共 ${data.total} 条任务。`);
  if (!state.task && data.items.length) await load(data.items[0].id);
});
$('filter').onchange = () => run(async () => { state.offset = 0; await list(); });
$('find').onclick = () => run(async () => { state.offset = 0; await list(); });
$('prev-page').onclick = () => run(async () => { state.offset = Math.max(0, state.offset - 20); await list(); });
$('next-page').onclick = () => run(async () => { state.offset += 20; await list(); });
$('save-draft').onclick = () => run(() => save('draft'));
$('confirm').onclick = () => run(() => save('confirmed'));
$('next-task').onclick = () => run(async () => {
  if (!leaveAllowed()) return;
  const data = await json('/api/annotations/next' + (state.task ? '?exclude_id=' + state.task.id : ''));
  if (data.item) await load(data.item.id); else message('没有其他未完成录音。');
});
$('export-all').onclick = () => run(() => download()); $('export-one').onclick = () => run(() => download(true));
$('import-file').onchange = () => run(async () => {
  const file = $('import-file').files[0]; if (!file) return;
  if (file.size > 5 * 1024 * 1024) throw new Error('任务清单不能超过 5 MiB');
  const body = JSON.stringify(JSON.parse(await file.text()));
  const data = await json('/api/v1/integration/annotation-tasks', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body });
  await list(); message(`已接入 ${data.items.length} 条任务；音频需按 SHA256 同步。`); $('import-file').value = '';
});
$('audio-file').onchange = () => run(async () => {
  if (!state.task) throw new Error('请先选择任务');
  const file = $('audio-file').files[0]; if (!file) return;
  await json(`/api/annotations/tasks/${state.task.id}/audio`, { method: 'PUT', headers: { 'Content-Type': 'audio/wav' }, body: file });
  if (!state.dirty) await load(state.task.id); else message('音频已上传。请先保存当前编辑，再刷新回听。');
  $('audio-file').value = '';
});
$('audio').onerror = () => { $('audio-status').textContent = '浏览器无法解码此音频，请核对标准 WAV 文件。'; };
window.addEventListener('beforeunload', e => { if (state.dirty || state.editing || state.proposal || $('actual').value || $('note').value) { e.preventDefault(); e.returnValue = ''; } });
positions();
run(async () => {
  const data = await list(); const id = new URLSearchParams(location.search).get('task');
  if (id || data.items.length) await load(id || data.items[0].id);
  else message('标注服务已连接。暂无任务，请由管理端同步真实录音。');
});
