import test from 'node:test';
import assert from 'node:assert/strict';
import { annotationFromForm, describe, reviewComplete, TYPES } from './core.mjs';
test('all eight annotation types are represented', () => assert.equal(Object.keys(TYPES).length, 8));
test('character and terminal boundary use separate indices', () => {
  const a = annotationFromForm({ type: 'insertion', position: '4', actual: 'a5', note: '' }, 'a');
  assert.equal(a.char_index, null); assert.equal(a.boundary_index, 4);
  assert.match(describe(a, Array.from('你好世界')), /句尾/);
});
test('invalid count and missing actual pronunciation are rejected', () => {
  assert.throws(() => annotationFromForm({ type: 'repetition', position: '0', count: '1', note: '' }, 'a'));
  assert.throws(() => annotationFromForm({ type: 'tone', position: '0', actual: '', note: '' }, 'a'));
});
test('empty gold and unreviewed prelabels require explicit review', () => {
  assert.ok(reviewComplete([{ id: 'm' }], {}, [], true));
  assert.ok(reviewComplete([], {}, [], false));
  assert.equal(reviewComplete([{ id: 'm' }], { m: 'rejected' }, [], true), null);
});
