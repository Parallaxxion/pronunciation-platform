const e = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

export function recordingMetadata(row) {
  const device = row.device && typeof row.device === 'object' ? row.device : {};
  const fields = [['录音编号', row.recording_id], ['学生匿名编号', row.speaker_id],
    ['题目 / 版本', `${row.question_id} / ${row.question_snapshot?.question_version ?? '未提供'}`],
    ['录音次数', row.take_no], ['录音时间', row.recorded_at], ['数据来源', row.data_source],
    ['记录版本', row.version], ['设备信息', Object.keys(device).length ? JSON.stringify(device) : '历史记录未提供设备信息']];
  return `<div class="detail-grid">${fields.map(([k,v])=>`<div><small>${e(k)}</small><span class="wrap-value">${e(v)}</span></div>`).join('')}</div>`;
}

export const goldNames = {substitution:'声韵母误读',tone:'声调偏误',intonation:'语调偏误',
  omission:'漏读',repetition:'重复',insertion:'增读',filler:'填充词',pause:'停顿'};

export function goldView(task) {
  const gold = task.gold;
  if (!gold) return '<p class="notice">等待标注工作台人工确认。机器诊断尚未成为人工金标。</p>';
  return `<h3>人工确认结果 · 第 ${e(gold.version)} 版</h3><p class="muted">确认时间：${e(gold.confirmed_at)} · 确认身份：${e(gold.confirmed_by)}</p>${task.machine_changed_since_confirmation?'<p class="notice">机器诊断在人工确认后更新；已保留原人工金标，需标注人员决定是否复核。</p>':''}${gold.annotations.length?`<div class="scroll-table"><table><thead><tr><th>偏误类型</th><th>位置</th><th>实际读音 / 描述</th></tr></thead><tbody>${gold.annotations.map(a=>`<tr><td>${e(goldNames[a.type]??a.type)}</td><td>${a.char_index!=null?`第 ${e(a.char_index+1)} 个汉字`:`字间 ${e(a.boundary_index)}（0 为句首）`}</td><td>${e(a.actual??a.detail??'')}${a.repeat_count!=null?`额外重复 ${e(a.repeat_count)} 次`:''}${a.duration_ms!=null?`停顿 ${e(a.duration_ms)} 毫秒`:''}</td></tr>`).join('')}</tbody></table></div>`:'<p class="success">人工已确认：未标记偏误。</p>'}${gold.note?`<p>标注备注：${e(gold.note)}</p>`:''}`;
}
