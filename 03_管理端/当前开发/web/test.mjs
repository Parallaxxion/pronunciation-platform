import test from 'node:test';
import assert from 'node:assert/strict';
import {
  uploadForm,
  assertReceipt,
  audioExtension
} from './queue.mjs';
import {
  displayPinyin
} from './pinyin.mjs';
import {levelOptions} from './options.mjs';
import {clearStudentCapture, questionItems, pipelineMessage} from './session.mjs';
test('新增表单必须包含可提交的九个等级，筛选额外包含全部等级',()=>{
 const create=levelOptions(1,false);
 assert.equal((create.match(/<option /g)||[]).length,9);
 assert.ok(create.includes('<option value="1" selected>1 级</option>'));
 assert.ok(create.includes('<option value="9">9 级</option>'));
 assert.equal((levelOptions().match(/<option /g)||[]).length,10);
});
test('展示带调拼音，同时兼容轻声、ü、iu、ui 和已有带调值', () => {
  for (const [input, expected] of Object.entries({
      wo3: 'wǒ',
      xi1: 'xī',
      xi2: 'xí',
      xi3: 'xǐ',
      xi4: 'xì',
      a5: 'a',
      ma0: 'ma',
      ma5: 'ma',
      nv3: 'nǚ',
      'lu:4': 'lǜ',
      liu2: 'liú',
      gui4: 'guì',
      ou3: 'ǒu',
      xue2: 'xué',
      shue2: 'shué',
      zhong1: 'zhōng',
      wen2: 'wén',
      '<img onerror=x>': '<img onerror=x>',
      xi6: 'xi6',
      'nǐ': 'nǐ'
    })) assert.equal(displayPinyin(input), expected);
});
test('上传重试保持同一客户端录音编号和练习编号', () => {
  const take = {
    id: 'take-1',
    practice: 'practice-1',
    time: '2026-11-25T10:00:00Z',
    duration: 1200,
    device: {
      os: 'test'
    },
    blob: new Blob(['fixture'], {
      type: 'audio/webm'
    })
  };
  for (let i = 0; i < 2; i++) {
    const form = uploadForm(take);
    assert.equal(form.get('client_recording_id'), 'take-1');
    assert.equal(form.get('practice_session_id'), 'practice-1');
    assert.equal(form.get('audio').type, 'audio/webm');
    assert.equal(form.get('recorded_at'), take.time);
  }
});
test('没有持久化上传回执时不能释放本机录音', () => {
  for (const r of [{}, {
      recording_id: 'R1'
    }, {
      status: 'uploaded'
    }, {
      recording_id: 'R1',
      status: 'failed'
    }]) assert.throws(() => assertReceipt(r));
  assert.equal(assertReceipt({
    recording_id: 'R1',
    status: 'uploaded',
    duplicate: true
  }).recording_id, 'R1')
});
test('选择文件与下载保留实际音频格式，不把 MP3/WAV 标成 WebM', () => {
  for (const [mime, ext] of [['audio/wav','wav'],['audio/webm;codecs=opus','webm'],
      ['audio/mp4','m4a'],['audio/mpeg','mp3'],['audio/ogg','ogg'],['audio/flac','flac']]) {
    const blob = new Blob(['fixture'], {type:mime});
    assert.equal(audioExtension(blob), ext);
    assert.equal(uploadForm({blob}).get('audio').name, 'recording.' + ext);
  }
  assert.equal(audioExtension({type:'',name:'authorized.WAV'}), 'wav');
  assert.equal(audioExtension({type:'',name:'unrecognized.exe'}), 'bin');
  assert.equal(uploadForm({blob:new Blob(['fixture']),audio_extension:'ogg'}).get('audio').name, 'recording.ogg');
});
test('切换账号清除题目和试听对象，不删除已按账号隔离的草稿', () => {
  const state = {preview:'blob:previous-user',question:{id:'old'},take:{id:'draft'},
    queueRows:[{owner:'previous-user'}],serverRows:[{recording_id:'old'}],student:{anonymous_id:'old'},
    studentResultId:'old-recording',studentResultPending:true};
  const revoked=[];
  clearStudentCapture(state, url => revoked.push(url));
  assert.deepEqual(revoked, ['blob:previous-user']);
  assert.equal(state.preview,null);
  assert.equal(state.question,null);
  assert.equal(state.take,null);
  assert.deepEqual(state.queueRows,[]);
  assert.deepEqual(state.serverRows,[]);
  assert.equal(state.studentResultId,'');
  assert.equal(state.studentResultPending,false);
  assert.deepEqual(state.student,{anonymous_id:'old'});
});
test('未知题库响应明确报错；统计报告不能被误判成失败', () => {
  assert.deepEqual(questionItems({items:[]}), []);
  assert.deepEqual(questionItems({questions:[{id:'L1-1'}]}), [{id:'L1-1'}]);
  assert.throws(() => questionItems({detail:'upstream failure'}), /返回结构/);
  assert.match(pipelineMessage('stats',{total:42}), /统计报告已更新/);
  assert.match(pipelineMessage('validate',{verdict:'fail'}), /未通过/);
  assert.match(pipelineMessage('publish',{published_count:42}), /42/);
  assert.doesNotMatch(pipelineMessage('publish',{}), /通过|成功/);
});

import {questionPayload, editableStatuses, importPayload} from './proposition.mjs';
test('命题编辑逐字对齐，保留乐观锁，禁止拼音缺项或误用带调输入',()=>{
 const input={level:'2',text:'你好，朋友！',pinyin:'ni3 hao3 peng2 you5',target_recordings:'',grammar:'问候，句式',status:'draft'};
 const body=questionPayload(input,{version:8,status:'draft'});
 assert.deepEqual(body.tokens,[{c:'你',py:'ni3'},{c:'好',py:'hao3'},{c:'朋',py:'peng2'},{c:'友',py:'you5'}]);
 assert.equal(body.expected_version,8); assert.equal(body.target_recordings,null);
 assert.deepEqual(body.grammar,['问候','句式']);
 assert.throws(()=>questionPayload({...input,pinyin:'ni3 hao3'}),/4 个汉字/);
 assert.throws(()=>questionPayload({...input,pinyin:'nǐ hǎo péng you'}),/数字声调/);
 assert.throws(()=>questionPayload({...input,text:'!!!'}),/汉字/);
 assert.deepEqual(editableStatuses('published'),['published','rejected']);
 assert.ok(!editableStatuses(null).includes('published'));
});
test('批量导入先拒绝无效JSON和空批次，不静默改写来源状态',()=>{
 assert.throws(()=>importPayload('{'),/JSON/);
 assert.throws(()=>importPayload('{}'),/1–2000/);
 assert.throws(()=>importPayload('[]'),/1–2000/);
 const row={question_id:'L1-001',status:'published'};
 assert.deepEqual(importPayload(JSON.stringify([row])),{items:[row]});
 assert.deepEqual(importPayload(JSON.stringify({items:[row]})),{items:[row]});
});

import {MutationKeys, responseError} from './session.mjs';
test('命题写入网络失败或5xx保持同一幂等键，确认成功后才生成新操作',()=>{
 let n=0;const keys=new MutationKeys(()=>`operation-${++n}`);
 const op=keys.begin('/questions','POST','{"text":"你好"}');
 assert.equal(keys.begin('/questions','POST','{"text":"你好"}').key,op.key);
 keys.settle(op,503);
 assert.equal(keys.begin('/questions','POST','{"text":"你好"}').key,op.key);
 assert.notEqual(keys.begin('/questions','POST','{"text":"再见"}').key,op.key);
 keys.settle(op,201);
 assert.notEqual(keys.begin('/questions','POST','{"text":"你好"}').key,op.key);
});
test('批量导入与字段错误显示真实项目，不吞掉服务端校验信息',()=>{
 assert.equal(responseError({detail:{message:'整批未写入',errors:[{index:2,error:'缺少拼音'}]}},422),'整批未写入\n第 2 项：缺少拼音');
 assert.match(responseError({detail:[{loc:['body','email'],msg:'invalid email'}]},422),/email.*invalid email/);
});

import {signalMetrics} from './audio-level.mjs';
test('采集电平对静音和有声数据给出测量，非发音诊断或评分',()=>{
 assert.equal(signalMetrics(new Float32Array(100)).peakDb,-Infinity);
 const measured=signalMetrics(new Float32Array([.5,-.5,.5,-.5]));
 assert.equal(measured.peak,.5); assert.equal(measured.rms,.5);
 assert.ok(Math.abs(measured.peakDb+6.0206)<.001);
 assert.equal(signalMetrics([]).rmsDb,-Infinity);
});

import {fixedThemeLocation, applyFixedTheme} from './theme.mjs';
test('固定入口优先于旧风格参数，并保留页面和邮箱验证片段',()=>{
  const blue=fixedThemeLocation('https://demo.test/blue/?theme=ours&source=mail#verify=a%2Fb');
  assert.equal(blue.theme,'senior');
  assert.equal(blue.relativeURL,'/blue/?source=mail#verify=a%2Fb');
  const teal=fixedThemeLocation('https://demo.test/teal?theme=senior#recordings','/blue/');
  assert.equal(teal.theme,'senior');
  assert.equal(teal.relativeURL,'/blue/#recordings');
  assert.equal(fixedThemeLocation('https://demo.test/?theme=senior#student').relativeURL,'/blue/#student');
  assert.equal(fixedThemeLocation('https://demo.test/#home','/blue/').relativeURL,'/blue/#home');
});
test('同标签邮箱回调保留入口，明确旧参数可覆盖回调提示',()=>{
  assert.equal(fixedThemeLocation('https://demo.test/static/auth.html#verify=token','/blue/').relativeURL,'/blue/#verify=token');
  assert.equal(fixedThemeLocation('https://demo.test/static/auth.html?theme=ours#verify=token','/blue/').relativeURL,'/blue/#verify=token');
  assert.equal(fixedThemeLocation('https://demo.test/static/auth.html#verify=token',null).relativeURL,'/blue/#verify=token');
});
test('固定界面不依赖可用存储或风格下拉，导航只规范当前URL',()=>{
  const updates=[];
  const browser={
    location:new URL('https://demo.test/blue/?theme=ours#recordings'),
    document:{body:{dataset:{}},title:'',getElementById:()=>null},
    history:{replaceState:(_state,_title,url)=>updates.push(url)},
    get sessionStorage(){throw new Error('storage blocked');}
  };
  assert.equal(applyFixedTheme(browser).path,'/blue/');
  assert.equal(browser.document.body.dataset.theme,'senior');
  assert.equal(browser.document.title,'中文发音智能诊断与评价系统');
  assert.deepEqual(updates,['/blue/#recordings']);
});


import {rolePages, rolePage, assertActiveRole, completeUploadedTake} from './roles.mjs';
test('登录前没有业务菜单，学生与管理菜单互不混用',()=>{
 assert.deepEqual(rolePages(null,true),[]);
 assert.deepEqual(rolePages('student',false),[]);
 assert.deepEqual(rolePages('admin',false),[]);
 assert.deepEqual(rolePages('student',true),['student','queue','student-results']);
 for (const page of ['proposition','recordings','results','overview','history']) assert.ok(rolePages('admin',true).includes(page));
 assert.ok(!rolePages('admin',true).includes('student'));
});
test('深链接服从当前角色，不因已有另一种cookie改变身份',()=>{
 const bothCookies={activeRole:'student',student:{anonymous_id:'S1'},admin:{role:'admin'}};
 assert.equal(rolePage(bothCookies.activeRole,'results'),'student');
 assert.equal(rolePage(bothCookies.activeRole,'proposition'),'student');
 assert.equal(rolePage(null,'recordings'),'home');
 assert.equal(rolePage('admin','student'),'overview');
 assert.equal(rolePage('student','queue'),'queue');
 assert.throws(()=>assertActiveRole(bothCookies.activeRole,'admin'),error=>error.status===403);
 assert.doesNotThrow(()=>assertActiveRole('admin','admin'));
});
test('成功回执保存后清除已完成题与试听，待录列表移除本题且保留回执',()=>{
 const receipt={recording_id:'R1',status:'uploaded'};
 const take={id:'T1',owner:'S1',question:'Q1',status:'uploaded',receipt};
 const state={student:{anonymous_id:'S1'},question:{id:'Q1'},take,preview:'blob:finished',catalogRows:[{id:'Q1'},{id:'Q2'}],catalogOffset:8};
 const revoked=[];
 assert.equal(completeUploadedTake(state,take,url=>revoked.push(url)),true);
 assert.equal(state.question,null);assert.equal(state.take,null);assert.equal(state.preview,null);
 assert.deepEqual(revoked,['blob:finished']);assert.deepEqual(state.catalogRows,[{id:'Q2'}]);
 assert.equal(state.catalogOffset,0);assert.equal(state.lastReceipt,receipt);
});
test('失败、未确认和其他账号上传不会清题或丢弃待传录音',()=>{
 for(const override of [{status:'failed'},{receipt:null},{receipt:{status:'failed',recording_id:'R1'}},{owner:'S2'}]) {
  const take={id:'T1',owner:'S1',question:'Q1',status:'uploaded',receipt:{recording_id:'R1',status:'uploaded'},...override};
  const state={student:{anonymous_id:'S1'},question:{id:'Q1'},take,preview:'blob:keep',catalogRows:[{id:'Q1'}]};
  const before=structuredClone(state);
  assert.equal(completeUploadedTake(state,take,()=>assert.fail('must not revoke')),false);
  assert.deepEqual(state,before);
 }
});
test('补传旧题成功保留当前不同题的录音草稿与试听',()=>{
 const currentTake={id:'T2',blob:{local:true}};
 const state={student:{anonymous_id:'S1'},question:{id:'Q2'},take:currentTake,preview:'blob:new',catalogRows:[{id:'Q1'},{id:'Q2'}]};
 const uploaded={id:'T1',owner:'S1',question:'Q1',status:'uploaded',receipt:{recording_id:'R1',status:'uploaded'}};
 assert.equal(completeUploadedTake(state,uploaded,()=>assert.fail('must keep new preview')),true);
 assert.equal(state.question.id,'Q2');assert.equal(state.take,currentTake);assert.equal(state.preview,'blob:new');
 assert.deepEqual(state.catalogRows,[{id:'Q2'}]);
});


import {recordingMetadata, goldView} from './maintenance.mjs';
test('录音详情显示时间、设备且不执行设备字段中的HTML',()=>{
 const html=recordingMetadata({recording_id:'R1',speaker_id:'S1',question_id:'Q1',take_no:1,recorded_at:'2026-12-07T12:00:00Z',device:{userAgent:'<script>alert(1)</script>'}});
 assert.ok(html.includes('2026-12-07T12:00:00Z'));assert.ok(html.includes('&lt;script&gt;'));assert.ok(!html.includes('<script>'));
 assert.ok(recordingMetadata({}).includes('历史记录未提供设备信息'));
});
test('未标注与人工确认无偏误有不同展示，金标版本保留',()=>{
 assert.ok(goldView({}).includes('等待标注工作台人工确认'));
 const gold={version:2,annotations:[],confirmed_at:'test',confirmed_by:'reviewer',note:''};
 assert.ok(goldView({gold}).includes('人工已确认：未标记偏误'));
 assert.ok(goldView({gold,machine_changed_since_confirmation:true}).includes('已保留原人工金标'));
});
test('学生结果页可访问但人工标注菜单仍只供管理端',()=>{
 assert.equal(rolePage('student','student-results'),'student-results');
 assert.equal(rolePage('student','annotations'),'student');
 assert.ok(rolePages('admin',true).includes('annotations'));
});
