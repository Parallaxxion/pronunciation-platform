// Real local services + actual configured model. Never run against a collection instance.
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';

const args=Object.fromEntries(process.argv.slice(2).reduce((a,v,i,all)=>i%2?a:[...a,[v.replace(/^--/,''),all[i+1]]],[]));
const base=args.base, data=path.resolve(args['data-dir']||''), out=path.resolve(args.output||'local-data/browser-evidence');
const url=new URL(base);
assert.equal(url.hostname,'127.0.0.1');assert.equal(url.protocol,'http:');
await fs.access(path.join(data,'DEMO_ONLY'));
const profile=JSON.parse(await fs.readFile(path.join(data,'demo-profile.json'),'utf8'));
assert.equal(profile.email_verification_enabled,false,'Never send test registration mail');
assert.equal(profile.diagnosis_enabled,true,'This test requires the actual configured model');
assert.equal(profile.fixtures_enabled,false);
await fs.mkdir(out,{recursive:true});
const token=(await fs.readFile(path.join(data,'access-token.txt'),'utf8')).trim();
const cfg=await (await fetch(base+'/api/portal/config')).json();
assert.equal(cfg.mode,'isolated_demo');assert.equal(cfg.fixtures_enabled,false);
const admin=async(p,method='GET',body)=>{
 const response=await fetch(base+'/api/v1/admin/'+p,{method,headers:{Authorization:'Bearer '+token,'Content-Type':'application/json','Idempotency-Key':crypto.randomUUID()},body:body==null?undefined:JSON.stringify(body)});
 if(!response.ok)throw new Error(`admin ${p}: ${response.status}`);return response.json();
};
const mod=process.env.PLAYWRIGHT_MODULE;
const {chromium}=await import(mod?pathToFileURL(mod).href:'playwright');
const browser=await chromium.launch({headless:true,...(process.env.BROWSER_EXECUTABLE?{executablePath:process.env.BROWSER_EXECUTABLE}:{})});
const context=await browser.newContext({viewport:{width:1440,height:1050},locale:'zh-CN'});
const page=await context.newPage();
const checks=[],errors=[];page.on('pageerror',e=>errors.push(e.message));
page.on('dialog',dialog=>dialog.accept()); // Isolated disposable demo mutations only.
const check=(condition,name)=>{assert.ok(condition,name);checks.push(name);};
const shot=async name=>page.screenshot({path:path.join(out,name+'.png'),fullPage:false});
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
let recordingId;
try {
 await page.goto(base+'/blue/');await page.getByRole('button',{name:/学生端/}).waitFor();
 await shot('01-登录入口');
 await page.locator('[data-action="choose-student"]').click();
 const email='week1207-'+crypto.randomUUID()+'@example.org',password=crypto.randomBytes(16).toString('hex');
 const reg=page.locator('[data-form="register"]');
 await reg.locator('[name="email"]').fill(email);await reg.locator('[name="password"]').fill(password);
 await reg.locator('[name="nationality"]').fill('测试');await reg.locator('[name="native_language"]').fill('英语');
 await reg.locator('[name="consent"]').check();await reg.locator('button').click();
 await page.route('**/api/auth/verify-email',async route=>{await wait(350);await route.continue();});
 await page.locator('[data-action="verify"]').click();
 const login=page.locator('[data-form="student-login"]');
 await login.locator('[name="email"]').fill(email);await login.locator('[name="password"]').fill(password);await login.locator('button').click();
 await page.locator('[data-form="catalog-search"]').waitFor();
 check(await page.locator('#nav a').count()===3,'student_role_has_only_three_student_menus');
 const identity=await (await context.request.get(base+'/gateway/student/api/auth/me')).json();
 const search=page.locator('[data-form="catalog-search"]');await search.locator('[name="q"]').fill('L1-012');await search.locator('button[type="submit"],button.primary').first().click();
 await page.locator('[data-action="choose-question"][data-id="L1-012"]').click();
 await page.getByRole('button',{name:'已选中',exact:true}).waitFor();
 await page.locator('#audio-file').setInputFiles(path.resolve(args.audio));
 await page.waitForFunction(()=>document.querySelector('#playback')?.getAttribute('src')?.startsWith('blob:'));
 await shot('02-学生选题与录音');
 const uploaded=page.waitForResponse(r=>r.url().endsWith('/gateway/student/api/recordings')&&r.request().method()==='POST');
 await page.locator('[data-action="save-take"]').click();
 const response=await uploaded;check(response.status()===201,'real_audio_upload');recordingId=(await response.json()).recording_id;
 const started=Date.now();let result;
 while(Date.now()-started<180000){
   const r=await context.request.get(base+'/gateway/student/api/recordings/'+recordingId+'/diagnosis');
   result=await r.json();if(['completed','failed'].includes(result.diagnosis?.status))break;await wait(1000);
 }
 check(result.diagnosis?.status==='completed','actual_model_student_result_complete');
 const diagnosisSeconds=(Date.now()-started)/1000;
 check(result.diagnosis?.model_version?.startsWith(args['expected-model']||'whisper:small'),'actual_server_model_identity');
 await page.goto(base+'/blue/#student-results?recording_id='+recordingId);
 await page.goto(base+'/blue/#queue');await page.locator('[data-action="student-result"][data-id="'+recordingId+'"]').click();
 await page.locator('#student-result .phonetics').waitFor();await shot('03-学生真实诊断结果');
 const unread=await (await context.request.get(base+'/gateway/student/api/questions/published?level=1&q=L1-012')).json();
 check(unread.total===0,'success_excludes_completed_question');
 check((await context.request.get(base+'/api/v1/admin/recordings')).status()===401,'student_cannot_read_admin');
 const stranger=await browser.newContext();
 check((await stranger.request.get(base+'/gateway/student/api/recordings/'+recordingId+'/diagnosis')).status()===401,'anonymous_cannot_read_diagnosis');await stranger.close();
 let managed;for(let i=0;i<30;i++){try{managed=await admin('recordings/'+recordingId);if(managed.diagnosis.status==='completed')break;}catch{}await wait(1000);}
 check(managed?.diagnosis.status==='completed','management_sync_real_result');
 const positions=items=>items.map(({type,char_index,boundary_index,actual})=>({type,char_index,boundary_index,actual}));
 check(JSON.stringify(positions(managed.diagnosis.errors))===JSON.stringify(positions(result.diagnosis.errors)),'student_management_error_type_position_match');
 await page.locator('[data-action="switch-role"]').click();await page.locator('[data-action="choose-admin"]').click();
 await page.locator('[data-form="admin-login"] input').fill(token);await page.locator('[data-form="admin-login"] button').click();
 await page.locator('[data-action="collection-targets"]').click();
 await page.locator('[data-form="collection-targets"] [name="default_target"]').fill('3');
 await page.locator('[data-form="collection-targets"] [name="rationale"]').fill('本地验收测试目标：每题 3 条；不是正式采集指标');
 const targetSaved=page.waitForResponse(r=>r.url().endsWith('/collection-targets')&&r.request().method()==='PUT');
 await page.locator('[data-form="collection-targets"] button').click();check((await targetSaved).ok(),'target_save_response');await page.locator('#detail').waitFor({state:'hidden'});await page.locator('#metrics').waitFor();
 check((await admin('statistics')).target_unknown_question_count===0,'target_config_and_gap');await shot('04-采集统计与目标');
 await page.locator('#nav a[href="#speakers"]').click();await page.locator('[data-action="speaker-recordings"][data-id="'+identity.anonymous_id+'"]').click();
 await page.locator('[data-action="detail"]').first().click();
 check((await page.locator('#detailContent').innerText()).includes('设备信息'),'recording_time_device_visible');
 await shot('05-按学生核查与设备信息');await page.locator('[data-action="close"]').click();
 const task=await admin('annotation-tasks/'+recordingId);check(task.prelabel_ready,'automatic_machine_prelabel_task');
 const annotation=await context.newPage(); await annotation.goto(base+'/annotation/');
 const idle=()=>annotation.waitForFunction(()=>!document.body.classList.contains('busy'));
 await idle(); await annotation.locator('#search').fill(recordingId);await annotation.locator('#find').click();await idle();
 for(let i=0;i<20&&await annotation.locator('.task-button').count()===0;i++){await wait(1000);await annotation.locator('#find').click();await idle();}
 check(await annotation.locator('.task-button').count()>0,'workbench_task_eventually_available');
 await annotation.locator('.task-button').first().click();await idle();
 check(await annotation.locator('#token-label').isHidden(),'annotation_uses_admin_session');
 await annotation.locator('#annotator').fill('服务器功能验收');
 const prelabels=annotation.locator('.entry.machine');
 if(await prelabels.count())check(await prelabels.first().evaluate(e=>getComputedStyle(e).borderTopStyle)==='dashed','actual_machine_prelabels_dashed');
 for(let i=0;i<await prelabels.count();i++)await prelabels.nth(i).getByRole('button',{name:'确认',exact:true}).click();
 async function add(type,pos,fields={}){
  await annotation.locator('#type').selectOption(type);
  await annotation.locator(['insertion','filler','pause'].includes(type)?'.boundary':'.char').nth(pos).click();
  for(const [id,value] of Object.entries(fields))await annotation.locator('#'+id).fill(String(value));
  await annotation.getByRole('button',{name:'应用到本条标注',exact:true}).click();
 }
 for(const [type,pos,fields] of [['substitution',0,{actual:'li3'}],['tone',0,{actual:'zhe1'}],['intonation',3,{note:'功能测试：句末上扬'}],['omission',1,{}],['repetition',2,{count:3}],['insertion',0,{actual:'a5'}],['filler',4,{actual:'嗯'}],['pause',2,{duration:1200}]])await add(type,pos,fields);
 await annotation.locator('#gold-note').fill('功能验收构造的八类标注，不是真人专家金标，不作为算法准确率证据。');
 await annotation.locator('#save-draft').click();await idle();check((await annotation.locator('#task-status').innerText()).includes('草稿'),'annotation_draft');
 await annotation.locator('#confirm').click();await idle();check((await annotation.locator('#task-status').innerText()).includes('已确认金标'),'annotation_confirm');
 await annotation.screenshot({path:path.join(out,'06-人工标注工作台.png'),fullPage:false});
 let gold; for(let i=0;i<30;i++){try{gold=(await admin('annotation-tasks/'+recordingId)).gold;if(gold?.annotations?.length)break;}catch{}await wait(1000);}
 check(gold?.annotations?.length>=8,'workbench_gold_mirrors_management');
 await annotation.locator('#next-task').click();await idle();check(!(await annotation.locator('#recording-title').innerText()).includes(recordingId),'next_unfinished_task');
 await annotation.close();
 await page.locator('#nav a[href="#annotations"]').click();await page.locator('[data-action="annotation-detail"][data-id="'+recordingId+'"]:visible').click();
 await page.getByText('人工确认结果 · 第 1 版').waitFor();await shot('06b-管理端同步金标');
 await page.locator('[data-action="annotation-history"]').click();await page.locator('#gold-history summary').waitFor();check((await page.locator('#gold-history').innerText()).includes('第 1 版'),'gold_history_ui');
 await page.locator('[data-action="close"]').click();
 check((await admin('annotations-export')).items.some(g=>g.recording_id===recordingId),'gold_json_export');
 // Reversible management operations on this test recording only.
 const before=await admin('recordings/'+recordingId);
 const deleted=await admin('recordings/'+recordingId,'DELETE',{expected_version:before.version});
 check((await admin('annotation-tasks?recording_id='+recordingId)).total===0,'deleted_recording_hides_annotation_task');
 await page.locator('#nav a[href="#history"]').click();
 const undoResponse=page.waitForResponse(r=>r.url().includes('/actions/')&&r.url().endsWith('/undo'));
 await page.locator('[data-action="undo"][data-id="'+deleted.action_id+'"]').click();await undoResponse;
 check(!(await admin('recordings/'+recordingId)).deleted,'delete_and_ui_undo_restore');await shot('07-操作历史与撤销');
 await page.locator('#nav a[href="#proposition"]').click();
 for(const [step,name] of [['validate','08-命题校验'],['stats',null],['publish','09-命题发布']]) {
   const response=page.waitForResponse(r=>r.url().includes('/gateway/proposition/api/pipeline/'+step));
   await page.locator('[data-step="'+step+'"]').click();const r=await response;const payload=await r.json();
   check(r.ok()&&(!payload.verdict||payload.verdict==='pass'),'proposition_'+step+'_gate');
   await page.waitForFunction(expected=>document.querySelector('#pipeline-result pre')?.textContent===expected,JSON.stringify(payload,null,2));
   if(name)await shot(name);
 }
 await page.locator('[data-action="prop-create"]').click();
 const form=page.locator('[data-form="prop-question"]'), qid='000-LOCAL-'+crypto.randomUUID();
 await form.locator('[name="question_id"]').fill(qid);
 await form.locator('[name="text"]').fill('今天我在学校学习。');
 await form.locator('[name="pinyin"]').fill('jin1 tian1 wo3 zai4 xue2 xiao4 xue2 xi2');
 await shot('10-命题新增表单');
 const saved=page.waitForResponse(r=>r.url().endsWith('/gateway/proposition/api/questions')&&r.request().method()==='POST');
 await form.locator('button').click();const savedResponse=await saved;
 const savedQuestion=(await savedResponse.json()).item;
 check(savedResponse.status()===201&&savedQuestion?.question_id===qid,'proposition_question_creation');
 await page.locator('#detail[open] h2').filter({hasText:qid}).waitFor();
 await shot('12-命题新增后详情');const deletion=page.waitForResponse(r=>r.request().method()==='DELETE'&&r.url().endsWith('/'+qid));
 await page.locator('[data-action="prop-delete"]').click();check((await deletion).ok(),'proposition_question_delete');
 check((await context.request.get(base+'/gateway/proposition/api/questions/'+qid)).status()===404,'proposition_test_question_soft_deleted');
 await page.setViewportSize({width:390,height:844});await page.locator('[data-action="switch-role"]').click();
 await shot('11-手机宽度入口');
 check(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1),'mobile_entry_no_horizontal_overflow');
 check(errors.length===0,'no_browser_page_errors');
 await fs.writeFile(path.join(out,'browser-result.json'),JSON.stringify({ok:true,checks,model:result.diagnosis.model_version,
    input:{file:path.basename(args.audio),sha256:crypto.createHash('sha256').update(await fs.readFile(args.audio)).digest('hex'),scope:'synthetic speech on campus server, not human accuracy evidence'},tone_report:profile.tone_report,
    configuration_source:'demo-profile.json written by the launcher; model identity verified in result',
    diagnosis:{status:result.diagnosis.status,recognized_text:result.diagnosis.recognized_text,errors:result.diagnosis.errors},
    elapsed_until_result_seconds:diagnosisSeconds,recording_id:recordingId,
    limitations:['No real SMTP','No real microphone capture','Gold was explicitly constructed for interface testing'],errors},null,2));
 console.log(JSON.stringify({ok:true,checks:checks.length,output:out}));
} catch(error) {
 await page.screenshot({path:path.join(out,'failure.png')}).catch(()=>{});
 await fs.writeFile(path.join(out,'browser-failure.json'),JSON.stringify({checks,errors,error:String(error)},null,2));
 throw error;
} finally {await browser.close();}
