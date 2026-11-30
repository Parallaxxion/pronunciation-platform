/* 命题题目管理工作台：全部写操作走真实接口，成功后重新从服务端读取。 */
const API = new URLSearchParams(location.search).get('api')
  || window.PROPOSITION_API_BASE || 'http://127.0.0.1:8001';
const $ = (id) => document.getElementById(id);
const state = {
  token: sessionStorage.getItem('proposition_service_token') || '',
  level: 1,
  items: [],
  stats: null,
  page: 0,
  pageSize: 50,
  editing: null,
  toastTimer: null,
};

function esc(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#039;');
}

function toast(message, kind = '') {
  const el = $('toast');
  el.textContent = message;
  el.className = 'toast show ' + kind;
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => { el.className = 'toast'; }, 4200);
}

function setNotice(message, bad = false) {
  const el = $('notice');
  el.textContent = message || '';
  el.className = 'notice' + (bad ? ' bad' : '');
}

function detailText(detail) {
  if (!detail) return '请求失败';
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail.map((x) => x.msg || JSON.stringify(x)).join('；');
  if (detail.message) return detail.message + (detail.errors ? '：' + JSON.stringify(detail.errors) : '');
  return JSON.stringify(detail);
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.token) headers.Authorization = 'Bearer ' + state.token;
  let response;
  try {
    response = await fetch(API + path, { ...options, headers, cache: 'no-store' });
  } catch (error) {
    const err = new Error('无法连接命题后端，请确认 8001 服务已启动');
    err.status = 0;
    throw err;
  }
  const type = response.headers.get('content-type') || '';
  if (type.includes('application/zip')) {
    if (!response.ok) throw Object.assign(new Error(`导出失败（HTTP ${response.status}）`), { status: response.status });
    return { blob: await response.blob(), headers: response.headers };
  }
  let data = null;
  try { data = await response.json(); } catch (_) { /* 空响应 */ }
  if (!response.ok) {
    const err = new Error(detailText(data && (data.detail || data)));
    err.status = response.status;
    err.data = data;
    throw err;
  }
  return data;
}

function authChip() {
  const el = $('auth-state');
  if (state.token) {
    el.textContent = '已设置服务令牌';
    el.className = 'chip';
  } else {
    el.textContent = '未设置令牌（仅可读）';
    el.className = 'chip bad';
  }
}

function fmt(value, fallback = '—') {
  return value === null || value === undefined ? fallback : value;
}

function renderStats() {
  const s = state.stats;
  if (!s) { $('stats').innerHTML = ''; return; }
  const cards = [
    ['题目总数', s.questions_total, '当前等级有效题目'],
    ['已有录音题目', s.covered_questions, `覆盖 ${s.coverage_rate ?? 0}%`],
    ['录音总数', s.rec_count_total, '按覆盖快照写回'],
    ['目标缺口', s.gap_total === null ? '目标未确认' : s.gap_total, '目标为 null 时不计 0'],
    ['目标未确认题', s.target_unknown_questions, '需补 target_recordings'],
    ['覆盖快照', s.snapshot_version || '未应用', s.snapshot_generated_at || '等待管理端回传'],
  ];
  $('stats').innerHTML = cards.map(([label, value, note]) =>
    `<div class="stat"><small>${esc(label)}</small><b>${esc(fmt(value))}</b><small>${esc(note)}</small></div>`).join('');
}

function filtered() {
  const keyword = $('keyword').value.trim().toLowerCase();
  const status = $('status').value;
  return state.items.filter((item) => {
    if (status && item.status !== status) return false;
    if (!keyword) return true;
    const py = (item.tokens || []).map((t) => (t.display_py || t.py || '')).join(' ');
    return [item.question_id, item.display_text || item.text, py]
      .some((value) => String(value || '').toLowerCase().includes(keyword));
  });
}

function renderTable() {
  const rows = filtered();
  const pages = Math.max(1, Math.ceil(rows.length / state.pageSize));
  if (state.page >= pages) state.page = pages - 1;
  const start = state.page * state.pageSize;
  const pageRows = rows.slice(start, start + state.pageSize);
  $('count').textContent = `共 ${rows.length} 题`;
  $('page-info').textContent = `${state.page + 1} / ${pages}`;
  $('prev').disabled = state.page === 0;
  $('next').disabled = state.page >= pages - 1;
  if (!pageRows.length) {
    $('tbody').innerHTML = '<tr><td colspan="11" class="empty">没有符合条件的题目</td></tr>';
    return;
  }
  $('tbody').innerHTML = pageRows.map((item) => {
    const py = (item.tokens || []).map((t) => t.display_py || t.py || '').join(' ');
    const deleted = item.deleted;
    const gap = item.target_recordings === null || item.target_recordings === undefined
      ? '—' : Math.max(0, Number(item.target_recordings) - Number(item.rec_count || 0));
    const actions = deleted
      ? `<button class="btn ghost" data-action="restore" data-id="${esc(item.question_id)}">恢复</button>`
      : `<button class="btn ghost" data-action="edit" data-id="${esc(item.question_id)}">编辑</button>
         <button class="btn danger" data-action="delete" data-id="${esc(item.question_id)}">删除</button>`;
    return `<tr>
      <td>${esc(item.question_id)}${deleted ? ' <span class="tag deleted">已删除</span>' : ''}</td>
      <td>${esc(item.level)}</td>
      <td title="${esc(item.display_text || item.text)}">${esc((item.display_text || item.text || '').slice(0, 40))}</td>
      <td class="muted">${esc(py.slice(0, 48))}</td>
      <td>${esc((item.grammar || []).join(', '))}</td>
      <td><span class="tag ${esc(item.status)}">${esc(item.status)}</span></td>
      <td>${esc(fmt(item.rec_count))}</td>
      <td>${esc(fmt(item.target_recordings, '未确认'))}</td>
      <td>${esc(gap)}</td>
      <td>v${esc(fmt(item.version))}</td>
      <td><div class="actions">${actions}
        <button class="btn ghost" data-action="history" data-id="${esc(item.question_id)}">历史</button>
        <button class="btn ghost" data-action="snapshot" data-id="${esc(item.question_id)}">快照</button>
      </div></td>
    </tr>`;
  }).join('');
}

async function loadStats() {
  try {
    state.stats = await api(`/api/statistics?level=${state.level}`);
    renderStats();
  } catch (error) {
    state.stats = null;
    renderStats();
    toast('统计加载失败：' + error.message, 'bad');
  }
}

async function loadQuestions() {
  try {
    const deleted = $('deleted').checked ? '&deleted=true' : '';
    const data = await api(`/api/questions?level=${state.level}${deleted}`);
    state.items = data.items || [];
    state.page = 0;
    renderTable();
    setNotice(`已从服务端读取 ${state.items.length} 题（${deleted ? '已删除' : '有效'}）`);
  } catch (error) {
    state.items = [];
    renderTable();
    setNotice('题库加载失败：' + error.message, true);
    toast('题库加载失败：' + error.message, 'bad');
  }
}

async function reload() {
  setNotice('正在从服务端读取…');
  await Promise.all([loadStats(), loadQuestions()]);
}

function newKey() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return 'key-' + Date.now() + '-' + Math.random().toString(16).slice(2);
}

function writeHeaders() {
  return { 'Content-Type': 'application/json', 'Idempotency-Key': newKey() };
}

function ensureToken() {
  if (state.token) return true;
  toast('写操作需要服务令牌，请先在上方输入并保存', 'bad');
  $('token').focus();
  return false;
}

function openEditor(questionId) {
  const item = questionId ? state.items.find((x) => x.question_id === questionId) : null;
  state.editing = item || null;
  $('editor-title').textContent = item ? '编辑题目 ' + item.question_id : '新增题目';
  $('e-id').value = item ? item.question_id : '';
  $('e-id').readOnly = Boolean(item);
  $('e-level').value = String(item ? item.level : state.level);
  $('e-text').value = item ? (item.display_text || item.text) : '';
  $('e-pinyin').value = item ? (item.tokens || []).map((t) => t.display_py || t.py).join(' ') : '';
  $('e-grammar').value = item ? (item.grammar || []).join(', ') : '';
  $('e-status').value = item ? item.status : 'draft';
  $('e-target').value = item && item.target_recordings !== null ? item.target_recordings : '';
  $('editor-error').textContent = '';
  $('editor').showModal();
}

function parseTokens(text, pinyin) {
  const chars = Array.from(text).filter((ch) => /[\u3400-\u9fff]/.test(ch));
  const pys = pinyin.trim() ? pinyin.trim().split(/\s+/) : [];
  if (!chars.length) throw new Error('题文没有汉字');
  if (chars.length !== pys.length) {
    throw new Error(`拼音数量(${pys.length})必须与汉字数量(${chars.length})一致，标点不计`);
  }
  return chars.map((ch, index) => ({ c: ch, py: pys[index] }));
}

async function saveEditor(event) {
  event.preventDefault();
  if (!ensureToken()) return;
  const text = $('e-text').value.trim();
  const pinyin = $('e-pinyin').value.trim();
  let tokens;
  try {
    tokens = parseTokens(text, pinyin);
  } catch (error) {
    $('editor-error').textContent = error.message;
    return;
  }
  const grammar = $('e-grammar').value.split(/[,，]/).map((x) => x.trim()).filter(Boolean);
  const targetRaw = $('e-target').value.trim();
  const target = targetRaw === '' ? null : Number(targetRaw);
  if (target !== null && (!Number.isInteger(target) || target < 0)) {
    $('editor-error').textContent = '目标录音数必须是非负整数或留空';
    return;
  }
  const body = {
    level: Number($('e-level').value),
    text,
    tokens,
    grammar,
    status: $('e-status').value,
    target_recordings: target,
  };
  const button = $('save');
  button.disabled = true;
  $('editor-error').textContent = '';
  try {
    if (state.editing) {
      body.expected_version = state.editing.version;
      await api(`/api/questions/${encodeURIComponent(state.editing.question_id)}`, {
        method: 'PUT', headers: writeHeaders(), body: JSON.stringify(body),
      });
      toast('题目已保存，版本已更新', 'ok');
    } else {
      const id = $('e-id').value.trim();
      if (id) body.question_id = id;
      await api('/api/questions', { method: 'POST', headers: writeHeaders(), body: JSON.stringify(body) });
      toast('题目已新增', 'ok');
    }
    $('editor').close();
    await reload();
  } catch (error) {
    if (error.status === 409) {
      $('editor-error').textContent = '版本冲突：' + error.message + '；已重新加载，请核对后重试。';
      await reload();
    } else if (error.status === 401 || error.status === 403) {
      $('editor-error').textContent = error.message;
      $('token').focus();
    } else {
      $('editor-error').textContent = '保存失败：' + error.message;
    }
  } finally {
    button.disabled = false;
  }
}

async function changeDeleted(questionId, restore) {
  if (!ensureToken()) return;
  const item = state.items.find((x) => x.question_id === questionId);
  if (!item) return;
  if (!restore && !confirm(`确认删除题目「${questionId}」？删除后可恢复，历史与快照保留。`)) return;
  const path = `/api/questions/${encodeURIComponent(questionId)}` + (restore ? '/restore' : '');
  try {
    await api(path, {
      method: restore ? 'POST' : 'DELETE',
      headers: writeHeaders(),
      body: JSON.stringify({ expected_version: item.version }),
    });
    toast(restore ? '题目已恢复' : '题目已软删除', 'ok');
    await reload();
  } catch (error) {
    if (error.status === 409) {
      toast('版本冲突：' + error.message, 'bad');
      await reload();
    } else {
      toast((restore ? '恢复' : '删除') + '失败：' + error.message, 'bad');
    }
  }
}

async function showHistory(questionId) {
  try {
    const data = await api(`/api/questions/${encodeURIComponent(questionId)}/history`);
    $('history-title').textContent = questionId + ' 版本历史';
    $('history-body').innerHTML = (data.items || []).map((entry) => `
      <details ${entry.version === data.items[data.items.length - 1].version ? 'open' : ''}>
        <summary>v${esc(entry.version)} · ${esc(entry.created_at || '')} · ${esc(entry.actor || '')}</summary>
        <pre>${esc(JSON.stringify(entry.body, null, 2))}</pre>
      </details>`).join('') || '<p class="muted">暂无历史</p>';
    $('history').showModal();
  } catch (error) {
    toast('历史读取失败：' + error.message, 'bad');
  }
}

async function showSnapshot(questionId) {
  try {
    const data = await api(`/api/questions/${encodeURIComponent(questionId)}/snapshot`);
    $('history-title').textContent = questionId + ' 当前快照';
    $('history-body').innerHTML = `<p class="muted">快照用于学生录音与历史核查；题目后续修改不会改变已保存快照。</p>
      <pre>${esc(JSON.stringify(data, null, 2))}</pre>`;
    $('history').showModal();
  } catch (error) {
    toast('快照读取失败：' + error.message, 'bad');
  }
}

async function publishLevel() {
  if (!ensureToken()) return;
  if (!confirm(`确认发布 ${state.level} 级？会执行校验、统计和人工复核门禁；未达标会返回失败原因。`)) return;
  try {
    const result = await api('/api/pipeline/publish', {
      method: 'POST', headers: writeHeaders(), body: JSON.stringify({ level: state.level }),
    });
    toast(`已发布 ${result.published_count ?? 0} 题；现在可在命题主页抽题。`, 'ok');
    await reload();
  } catch (error) {
    toast('发布失败：' + error.message, 'bad');
  }
}

async function exportBank() {
  if (!ensureToken()) return;
  try {
    const result = await api(`/api/export/questions?level=${state.level}`);
    const disposition = result.headers.get('content-disposition') || '';
    const match = /filename="([^"]+)"/.exec(disposition);
    const name = match ? match[1] : `proposition-export-L${state.level}.zip`;
    const url = URL.createObjectURL(result.blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = name;
    a.click();
    URL.revokeObjectURL(url);
    toast('已导出 ' + name + '（可用 verify_export.py 校验）', 'ok');
  } catch (error) {
    toast('导出失败：' + error.message, 'bad');
  }
}

const ACTION_LABELS = {
  create: '创建', update: '修改', delete: '删除', restore: '恢复',
  import: '导入', status: '状态', publish: '发布', coverage: '覆盖写回',
  recorded: '录音计数', undo: '撤销',
};

async function showActions() {
  if (!ensureToken()) return;
  try {
    const data = await api('/api/actions?limit=50');
    $('actions-body').innerHTML = (data.items || []).map((entry) => `
      <div class="row space" style="border:1px solid var(--line);border-radius:8px;padding:8px 10px;">
        <div>
          <b>${esc(ACTION_LABELS[entry.action] || entry.action)}</b>
          <span class="muted"> · ${esc(entry.question_id || '—')} · ${esc(entry.actor)} · ${esc(entry.created_at)}</span>
          ${entry.undone ? '<span class="tag deleted">已撤销</span>' : ''}
        </div>
        <button class="btn ghost" data-undo="${esc(entry.id)}" ${entry.can_undo ? '' : 'disabled'}>撤销</button>
      </div>`).join('') || '<p class="muted">暂无操作记录</p>';
    $('actions-dialog').showModal();
  } catch (error) {
    toast('操作记录读取失败：' + error.message, 'bad');
  }
}

async function undoAction(actionId) {
  if (!ensureToken()) return;
  if (!confirm('确认撤销这条操作？撤销会生成新的版本和审计记录。')) return;
  try {
    await api(`/api/actions/${encodeURIComponent(actionId)}/undo`, {
      method: 'POST', headers: writeHeaders(), body: '{}',
    });
    toast('操作已撤销', 'ok');
    await reload();
    await showActions();
  } catch (error) {
    toast('撤销失败：' + error.message, 'bad');
    if (error.status === 409) await reload();
  }
}

function bind() {
  $('token').value = state.token;
  authChip();
  $('save-token').addEventListener('click', () => {
    state.token = $('token').value.trim();
    if (state.token) sessionStorage.setItem('proposition_service_token', state.token);
    else sessionStorage.removeItem('proposition_service_token');
    authChip();
    toast(state.token ? '令牌已保存（仅当前标签页）' : '已清除令牌', 'ok');
  });
  $('level').addEventListener('change', () => { state.level = Number($('level').value); reload(); });
  $('status').addEventListener('change', renderTable);
  $('keyword').addEventListener('input', renderTable);
  $('deleted').addEventListener('change', reload);
  $('reload').addEventListener('click', reload);
  $('new').addEventListener('click', () => openEditor(null));
  $('publish').addEventListener('click', publishLevel);
  $('export').addEventListener('click', exportBank);
  $('actions').addEventListener('click', showActions);
  $('actions-close').addEventListener('click', () => $('actions-dialog').close());
  $('actions-body').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-undo]');
    if (button) undoAction(button.dataset.undo);
  });
  $('prev').addEventListener('click', () => { state.page -= 1; renderTable(); });
  $('next').addEventListener('click', () => { state.page += 1; renderTable(); });
  $('cancel').addEventListener('click', () => $('editor').close());
  $('editor-form').addEventListener('submit', saveEditor);
  $('history-close').addEventListener('click', () => $('history').close());
  $('tbody').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-action]');
    if (!button) return;
    const id = button.dataset.id;
    const action = button.dataset.action;
    if (action === 'edit') openEditor(id);
    if (action === 'delete') changeDeleted(id, false);
    if (action === 'restore') changeDeleted(id, true);
    if (action === 'history') showHistory(id);
    if (action === 'snapshot') showSnapshot(id);
  });
}

bind();
reload();
