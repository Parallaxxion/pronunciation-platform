"""Student result allowlist. Raw exceptions and unrelated private fields stay server-side."""
def text(value, limit):
    return value[:limit] if isinstance(value, str) else None


def public_result(result, recording_id, snapshot):
    status = {'done':'completed', 'completed':'completed', 'pending':'pending',
              'processing':'processing', 'failed':'failed'}.get(result.get('status'), 'failed')
    output = {'recording_id':recording_id, 'status':status, 'errors':[],
              'error_message':'诊断暂未完成，请联系维护者核查；已上传录音保留。' if status=='failed' else None}
    if status != 'completed':
        return output
    errors = result.get('errors')
    if not isinstance(errors, list) or len(errors) > 2000:
        return {**output, 'status':'failed', 'error_message':'诊断格式需要核查，录音已保留。'}
    count = len(snapshot['tokens'])
    for entry in errors:
        if not isinstance(entry, dict):
            return {**output, 'status':'failed', 'errors':[], 'error_message':'诊断格式需要核查。'}
        kind = entry.get('type')
        key = 'boundary_index' if kind == 'insertion' else 'char_index'
        index = entry.get(key)
        actual = text(entry.get('actual'), 200)
        if (kind not in ('substitution','tone','omission','insertion') or type(index) is not int
                or not 0 <= index < count + int(kind == 'insertion')
                or kind != 'omission' and not actual):
            return {**output, 'status':'failed', 'errors':[], 'error_message':'诊断位置或内容需要核查。'}
        value = {'type':kind, key:index, 'actual':actual if kind != 'omission' else None,
                 'expected':None if kind=='insertion' else snapshot['tokens'][index]['py']}
        output['errors'].append(value)
    output['recognized_text'] = text(result.get('recognized_text'), 4000)
    output['model_version'] = text(result.get('model_version'), 300)
    output['evidence_kind'] = result.get('evidence_kind') if result.get('evidence_kind') in (
        'asr_text_proxy','acoustic','asr_with_acoustic_evidence','manual_hypothesis') else 'unknown'
    output['limitations'] = [x[:1000] for x in result.get('limitations', [])[:20] if isinstance(x,str)] if isinstance(result.get('limitations'),list) else []
    return output
