// Disposable local workspace only; no real email, recording or algorithm claims.
import fs from 'node:fs/promises';
import path from 'node:path';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import {pathToFileURL} from 'node:url';
const args=Object.fromEntries(process.argv.slice(2).reduce((a,v,i,all)=>i%2?a:[...a,[v.replace(/^--/,''),all[i+1]]],[]));
const base=args.base,data=path.resolve(args['data-dir']),out=path.resolve(args.output);
assert.equal(new URL(base).hostname,'127.0.0.1');
await fs.access(path.join(data,'DEMO_ONLY'));
assert.equal(JSON.parse(await fs.readFile(path.join(data,'demo-profile.json'))).email_verification_enabled,false);
const token=(await fs.readFile(path.join(data,'access-token.txt'),'utf8')).trim();
await fs.mkdir(out,{recursive:true});
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE?pathToFileURL(process.env.PLAYWRIGHT_MODULE).href:'playwright');
const browser=await chromium.launch({headless:true,...(process.env.BROWSER_EXECUTABLE?{executablePath:process.env.BROWSER_EXECUTABLE}:{})});
const admin=await browser.newContext({viewport:{width:1440,height:1000}}),student=await browser.newContext();
const page=await admin.newPage(),sp=await student.newPage();
const checks=[],errors=[];for(const p of [page,sp])p.on('pageerror',e=>errors.push(e.message));
const check=(ok,name)=>{assert.ok(ok,name);checks.push(name);};
const shot=async name=>page.screenshot({path:path.join(out,name+'.png')});
async function change(action,status){
 await page.locator(`[data-action="${action}"]`+(status?`[data-status="${status}"]`:'')).click();
 await page.locator('[data-form="account-change"] [name="reason"]').fill('隔离账号流程测试');
 const saved=page.waitForResponse(r=>r.url().includes('/api/student-accounts/')&&r.request().method()==='POST');
 await page.locator('[data-form="account-change"] button').click();
 check((await saved).ok(),action+'_'+(status||''));await page.locator('[data-form="account-edit"]').waitFor();
}
try{
 await page.goto(base+'/');await page.locator('[data-action="choose-admin"]').click();
 await page.locator('[data-form="admin-login"] input').fill(token);await page.locator('[data-form="admin-login"] button').click();
 await page.locator('#nav a[href="#accounts"]').click();await page.locator('[data-form="account-filter"]').waitFor();
 check((await page.locator('#content').innerText()).includes('学生账号管理'),'admin_account_menu');
 await page.locator('[data-action="account-invite"]').click();
 const f=page.locator('[data-form="account-invite"]'), email='account-'+crypto.randomUUID()+'@example.org',password=crypto.randomBytes(16).toString('hex');
 for(const [key,value] of Object.entries({email,nationality:'测试国籍',native_language:'英语',reason:'新增测试邀请'}))await f.locator(`[name="${key}"]`).fill(value);
 await f.locator('[name="chinese_level"]').selectOption('4');
 await f.locator('button').click();await page.locator('textarea[readonly]').waitFor();
 const invitation=await page.locator('textarea[readonly]').inputValue();check(invitation.includes('#invite='),'invite_link_created');
 await shot('01-管理员创建邀请');await sp.goto(invitation);
 const reg=sp.locator('[data-form="register"]');await reg.waitFor();
 check(await reg.locator('[name="email"]').inputValue()===email,'student_invite_email_prefilled');
 check(await reg.locator('[name="email"]').getAttribute('readonly')!==null,'invited_email_fixed');
 await reg.locator('[name="password"]').fill(password);await reg.locator('[name="consent"]').check();await reg.locator('button').click();
 await sp.locator('[data-action="verify"]').click();
 async function login(){const l=sp.locator('[data-form="student-login"]');await l.locator('[name="email"]').fill(email);await l.locator('[name="password"]').fill(password);await l.locator('button').click();await sp.locator('[data-form="catalog-search"]').waitFor();}
 await login();
 check(await sp.locator('#nav a[href="#accounts"]').count()===0,'student_cannot_see_account_management');
 const identity=await (await student.request.get(base+'/gateway/student/api/auth/me')).json();
 check(identity.chinese_level===4,'invitation_profile_registered');
 await page.locator('[data-action="close"]').click();
 await page.locator('[data-form="account-filter"] [name="q"]').fill(email);await page.locator('[data-form="account-filter"] button').click();
 await page.locator('[data-action="account-detail"]').click();await page.locator('[data-form="account-edit"]').waitFor();
 const edit=page.locator('[data-form="account-edit"]');await edit.locator('[name="native_language"]').fill('法语');await edit.locator('[name="reason"]').fill('资料纠正测试');
 const updated=page.waitForResponse(r=>r.url().includes('/api/student-accounts/')&&r.request().method()==='PUT');await edit.locator('button').click();check((await updated).ok(),'admin_update_profile');
 await page.locator('[data-form="account-edit"]').waitFor();
 check((await (await student.request.get(base+'/gateway/student/api/auth/me')).json()).native_language==='法语','student_sees_updated_profile');
 await change('account-status','disabled');
 check((await student.request.get(base+'/gateway/student/api/auth/me')).status()===401,'existing_student_session_revoked');
 await sp.reload();await sp.locator('[data-action="choose-student"]').click();
 const l=sp.locator('[data-form="student-login"]');await l.locator('[name="email"]').fill(email);await l.locator('[name="password"]').fill(password);
 const denied=sp.waitForResponse(r=>r.url().endsWith('/api/auth/login'));await l.locator('button').click();check((await denied).status()===403,'disabled_login_rejected');
 await shot('02-停用账号及操作历史');
 // Undo the current version via visible audit history.
 await page.locator('#detailContent details').first().locator('summary').click();await change('account-undo');
 check((await student.request.get(base+'/gateway/student/api/auth/me')).status()===401,'undo_does_not_restore_old_session');await login();
 await change('account-status','deleted');check((await student.request.get(base+'/gateway/student/api/auth/me')).status()===401,'soft_delete_revokes_session');
 await change('account-status','active');
 const response=await student.request.post(base+'/gateway/student/api/auth/login',{headers:{Origin:base},data:{email,password}});check(response.ok(),'restored_account_can_login');
 check((await (await student.request.get(base+'/gateway/student/api/auth/me')).json()).anonymous_id===identity.anonymous_id,'identity_preserved_after_restore');
 check((await student.request.get(base+'/api/student-accounts')).status()===401,'student_cannot_call_admin_account_api');
 await shot('03-恢复账号与历史');
 await page.setViewportSize({width:390,height:844});await page.locator('[data-action="close"]').click();await shot('04-手机宽度账号列表');
 check(errors.length===0,'no_browser_runtime_errors');
 const result={ok:true,date:'2026-12-09',scope:'disposable local accounts; no SMTP or audio testing',checks,errors};
 await fs.writeFile(path.join(out,'accounts-browser.json'),JSON.stringify(result,null,2));console.log(JSON.stringify(result));
}catch(error){await page.screenshot({path:path.join(out,'failure.png')});await fs.writeFile(path.join(out,'failure.txt'),error.stack+'\n'+await page.locator('body').innerText()+'\nSTUDENT\n'+await sp.locator('body').innerText());throw error;}
finally{await browser.close();}
