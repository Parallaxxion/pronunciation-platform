export const TYPES = {
  substitution: '声韵母误读', tone: '声调偏误', intonation: '语调偏误',
  omission: '漏读', repetition: '重复', insertion: '增读', filler: '填充词', pause: '停顿',
};
export const CHAR_TYPES = new Set(['substitution', 'tone', 'intonation', 'omission', 'repetition']);
export function describe(a, chars) {
  const where = CHAR_TYPES.has(a.type)
    ? `第 ${a.char_index + 1} 字「${chars[a.char_index] ?? '?'}」`
    : a.boundary_index === 0 ? '句首' : a.boundary_index === chars.length ? '句尾'
      : `「${chars[a.boundary_index - 1]}」与「${chars[a.boundary_index]}」之间`;
  return `${where} · ${TYPES[a.type] || a.type}${a.actual ? ` · 实际：${a.actual}` : ''}`
    + (a.count ? ` · 共 ${a.count} 次` : '') + (a.duration_ms ? ` · ${a.duration_ms} ms` : '')
    + (a.note ? ` · ${a.note}` : '');
}
export function annotationFromForm(form, id, sourcePrelabel = null) {
  const type = form.type;
  const value = { id, type, char_index: null, boundary_index: null, actual: null,
    note: form.note.trim(), count: null, duration_ms: null, source_prelabel_id: sourcePrelabel };
  if (!TYPES[type]) throw new Error('请选择标注类型');
  if (!/^\d+$/.test(String(form.position))) throw new Error('请点击题面选择标注位置');
  value[CHAR_TYPES.has(type) ? 'char_index' : 'boundary_index'] = Number(form.position);
  if (['substitution', 'tone', 'insertion', 'filler'].includes(type)) {
    value.actual = form.actual.trim();
    if (!value.actual) throw new Error('请填写实际读音或填充音');
  }
  if (type === 'intonation' && !value.note) throw new Error('请说明语调问题');
  if (type === 'repetition') {
    if (!/^\d+$/.test(form.count) || Number(form.count) < 2) throw new Error('总出现次数至少为 2');
    value.count = Number(form.count);
  }
  if (type === 'pause') {
    if (!/^\d+$/.test(form.duration_ms) || Number(form.duration_ms) <= 0) throw new Error('请填写正整数毫秒时长');
    value.duration_ms = Number(form.duration_ms);
  }
  return value;
}
export function reviewComplete(prelabels, decisions, annotations, noErrors) {
  if (prelabels.some(p => !decisions[p.id])) return '请逐条确认、修正或驳回机器预标';
  if (!annotations.length && !noErrors) return '没有偏误时请明确勾选“已回听，确认无偏误”';
  if (annotations.length && noErrors) return '已有偏误标注，请取消“确认无偏误”';
  return null;
}
