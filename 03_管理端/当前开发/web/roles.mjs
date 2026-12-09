const STUDENT_PAGES = ['student', 'queue', 'student-results'];
const ADMIN_PAGES = ['overview', 'proposition', 'recordings', 'results', 'questions', 'speakers', 'accounts', 'history', 'annotations'];

export function rolePages(role, authenticated = false) {
  if (!authenticated) return [];
  return role === 'student' ? [...STUDENT_PAGES] : role === 'admin' ? [...ADMIN_PAGES] : [];
}

export function rolePage(role, requested) {
  const pages = role === 'student' ? STUDENT_PAGES : role === 'admin' ? ADMIN_PAGES : [];
  return pages.includes(requested) ? requested : pages[0] || 'home';
}

export function assertActiveRole(actual, required) {
  if (actual !== required) {
    const error = new Error('请先切换并登录对应的工作区');
    error.status = 403;
    throw error;
  }
}

// Call only after the receipt has been persisted. Never remove IndexedDB drafts.
export function completeUploadedTake(state, take, revoke = url => URL.revokeObjectURL(url)) {
  if (take.status !== 'uploaded' || take.receipt?.status !== 'uploaded' || !take.receipt.recording_id ||
      take.owner !== state.student?.anonymous_id) return false;
  state.lastReceipt = take.receipt;
  state.catalogRows = (state.catalogRows || []).filter(row => (row.id ?? row.question_id) !== take.question);
  state.catalogOffset = 0;
  if ((state.question?.id ?? state.question?.question_id) === take.question) {
    state.question = null;
    state.take = null;
    if (state.preview) revoke(state.preview);
    state.preview = null;
  }
  return true;
}
