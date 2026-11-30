// Form rules shared by both themes. The service remains the source of truth.
export function questionPayload(data, current = null) {
  const text = String(data.text ?? '').trim();
  const chars = [...text].filter(c => /\p{Unified_Ideograph}/u.test(c));
  const syllables = String(data.pinyin ?? '').trim().split(/\s+/).filter(Boolean);
  if (!chars.length) throw new Error('题目至少需要一个汉字');
  if (chars.length !== syllables.length) throw new Error(`题目有 ${chars.length} 个汉字，需要 ${chars.length} 个拼音；目前填写 ${syllables.length} 个。标点不计。`);
  if (syllables.some(py => !/^[a-züv:]+[0-5]$/i.test(py))) throw new Error('请使用数字声调拼音，例如 wo3 xi3 huan1，轻声用 5，ü 可写 v。每字之间以空格分隔。');
  const value = {level: Number(data.level), text,
    tokens:chars.map((c,i)=>({c,py:syllables[i]})),
    grammar:String(data.grammar??'').split(/[,，\n]/).map(x=>x.trim()).filter(Boolean),
    target_recordings:data.target_recordings === '' ? null : Number(data.target_recordings),
    status:data.status || current?.status || 'draft'};
  if (current) value.expected_version=current.version;
  else if (data.question_id?.trim()) value.question_id=data.question_id.trim();
  return value;
}

export function editableStatuses(current) {
  const flow={draft:['validated','rejected'],validated:['ready','rejected','draft'],
    rejected:['draft'],ready:['rejected'],published:['rejected']};
  return current ? [current,...(flow[current]??[])] : ['draft','ready'];
}

export function importPayload(input) {
  let payload;
  try { payload=JSON.parse(input); } catch {throw new Error('JSON 格式错误，请检查引号、逗号和括号');}
  const items=Array.isArray(payload)?payload:payload?.items;
  if (!Array.isArray(items) || !items.length || items.length>2000) throw new Error('请提供包含 1–2000 道题目的数组或 {"items":[…]} 对象');
  return {items};
}
