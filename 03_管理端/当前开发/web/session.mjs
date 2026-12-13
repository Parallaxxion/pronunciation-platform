// Clear account-bound views while keeping IndexedDB drafts isolated by owner.
export function clearStudentCapture(state, revoke = url => URL.revokeObjectURL(url)) {
  if (state.preview) revoke(state.preview);
  state.preview = null;
  state.studentLevel = null;
  state.question = null;
  state.take = null;
  state.queueRows = [];
  state.serverRows = [];
  state.lastReceipt = null;
  clearTimeout(state.resultTimer);
  state.studentResultId = '';
  state.studentResultPending = false;
  state.catalogRows = [];
  state.catalogOffset = 0;
  state.catalogQuery = '';
}

export function questionItems(payload) {
  const items = Array.isArray(payload) ? payload : payload?.items ?? payload?.questions;
  if (!Array.isArray(items)) throw new Error('题库服务返回结构不符合约定，请联系命题组核对，未将其当作空题库');
  return items;
}

export function pipelineMessage(step, result) {
  if (typeof result?.message === 'string') return result.message;
  if (step === 'stats') return '统计报告已更新，请查看覆盖情况与缺口';
  if (result?.verdict === 'pass') return step === 'publish' ? '发布检查通过' : '校验通过';
  if (result?.verdict && result.verdict !== 'pass') return '检查未通过，请查看报告中的具体缺口';
  if (step === 'publish' && Number.isInteger(result?.published_count)) return `本次发布 ${result.published_count} 道题目`;
  return '服务已返回运行报告，请核对具体结果';
}

// Retain the same operation key when a network error leaves the outcome unknown.
export class MutationKeys {
  constructor(generate = () => crypto.randomUUID()) { this.pending = new Map(); this.generate = generate; }
  begin(path, method, body) {
    const signature = JSON.stringify([method, path, body ?? null]);
    if (!this.pending.has(signature)) this.pending.set(signature, this.generate());
    return {signature, key:this.pending.get(signature)};
  }
  settle(operation, status) {
    if (status >= 200 && status < 500) this.pending.delete(operation.signature);
  }
}

export function responseError(payload, status) {
  const detail=payload?.error??payload?.detail;
  if(typeof detail==='string') return detail;
  if (detail?.message) {
    const problems=Array.isArray(detail.errors)?detail.errors.slice(0,6).map(x=>`第 ${x.index} 项：${x.error}`).join('\n'):'';
    return detail.message+(problems?'\n'+problems:'');
  }
  if(Array.isArray(detail)) return detail.slice(0,6).map(x=>`${(x.loc??[]).filter(y=>y!=='body').join(' / ')}：${x.msg??'输入无效'}`).join('\n');
  return `请求失败（${status}），请检查输入或登录状态`;
}
