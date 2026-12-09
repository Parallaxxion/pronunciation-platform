"""Start an isolated three-service workspace. Never uses upstream production databases."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import secrets
import shutil
import socket
import subprocess
import sys
import time
import wave

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
BACKEND=HERE.parent/'backend'

def check_ports_available(ports):
    for port in ports:
        with socket.socket() as sock:
            # Match Uvicorn's POSIX listener: completed connections in TIME_WAIT
            # must not prevent an immediate restart, but live listeners still do.
            if os.name == 'posix':sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            sock.bind(('127.0.0.1',port))

def without_mail_settings(env):
    return {key:value for key,value in env.items()
            if not key.startswith('SMTP_') and key not in {'EMAIL_VERIFICATION_REQUIRED','EMAIL_VERIFICATION_PATH'}}

def email_environment(enabled, config_file, student_source, inherited=None):
    """Preflight only: no SMTP connection and no secrets in command-line output."""
    if not enabled:
        if config_file is not None:raise SystemExit('--email-config-file须同时启用--enable-email-verification')
        return {}
    try:
        helpers=runpy.run_path(str(student_source/'backend/app/services/mail_config.py'))
        env=dict(os.environ if inherited is None else inherited)
        if config_file is not None:
            path=Path(config_file)
            if not path.is_absolute() or path.is_symlink() or path.resolve().is_relative_to(ROOT):
                raise ValueError('private config location')
            info=path.stat()
            if not path.is_file() or info.st_size>16384 or (os.name=='posix' and (info.st_mode&0o077 or info.st_uid!=os.getuid())):
                raise ValueError('private config permissions')
            config=json.loads(path.read_text(encoding='utf-8'))
            allowed=helpers['SMTP_KEYS']|{'EMAIL_VERIFICATION_PATH'}
            if (not isinstance(config,dict) or set(config)-allowed
                    or any(not isinstance(v,str) or '\x00' in v for v in config.values())):
                raise ValueError('private config format')
            # A supplied file is authoritative; do not silently fill missing
            # credentials from a possibly unrelated shell account.
            env=config
        mail=helpers['smtp_settings'](env,strict=True)
        mail['EMAIL_VERIFICATION_PATH']=helpers['verification_path'](env.get('EMAIL_VERIFICATION_PATH','/blue/'))
        mail['EMAIL_VERIFICATION_REQUIRED']='1'
        return mail
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit('真实邮件配置不完整：须有HOST、PORT(465/587)、USER、PASSWORD、FROM；配置文件须位于仓库外且为600权限。未启动服务，未输出配置值。') from None

def copy_source(source,target):
    if not source.is_dir():raise SystemExit(f'源码目录不存在：{source}')
    ignored={'.git','.venv','node_modules','__pycache__','.pytest_cache','.mypy_cache','.ruff_cache','original','wav','runtime-data','annotation-data','.annotation-test','wheels'}
    manifest={str(p.relative_to(source)):hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(source.rglob('*')) if p.is_file() and not (set(p.relative_to(source).parts)&ignored)
              and p.suffix not in {'.db','.sqlite3','.pyc'} and p.name!='.env'}
    marker=target/'.source-manifest.json'
    if target.exists():
        if marker.exists():
            if json.loads(marker.read_text(encoding='utf-8'))!=manifest:raise SystemExit('上游源码版本改变，请使用新的 --data-dir；不覆盖已有测试数据')
        elif any(not (target/name).is_file() or hashlib.sha256((target/name).read_bytes()).hexdigest()!=digest for name,digest in manifest.items()):
            raise SystemExit('已有运行目录与源码不一致，请使用新的 --data-dir')
    else:
        shutil.copytree(source,target,ignore=shutil.ignore_patterns(*ignored,'*.db','*.sqlite3','*.pyc','.env'))
    marker.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')

def private_token(path):
    if path.exists():
        token=path.read_text(encoding='utf-8').strip()
        if len(token)<32:raise SystemExit('本机访问令牌文件无效；请使用新的演示目录')
    else:
        token=secrets.token_urlsafe(40)
        path.write_text(token,encoding='utf-8')
    path.chmod(0o600)
    return token

def run(args,cwd,env,log):
    subprocess.run([sys.executable,*args],cwd=cwd,env=env,stdout=log,stderr=subprocess.STDOUT,check=True)

def seed(root,token):
    sys.path.insert(0,str(BACKEND))
    from app import create_app
    from fastapi.testclient import TestClient
    app=create_app(root,accounts=[{'actor':'本机演示管理员','role':'admin','token_sha256':hashlib.sha256(token.encode()).hexdigest()}])
    headers={'Authorization':'Bearer '+token}
    with TestClient(app) as c:
        if c.get('/api/v1/admin/recordings',headers=headers).json()['total']:return
        def write(path,data):
            r=c.post('/api/v1/admin/'+path,headers={**headers,'Idempotency-Key':secrets.token_urlsafe(20)},json=data)
            r.raise_for_status();return r.json()
        s={'speaker_id':'DEMO-S001','nationality':'演示背景','language':'演示语言','level':1,'source':'synthetic_fixture'}
        if not c.get('/api/v1/admin/speakers/DEMO-S001',headers=headers).is_success:write('speakers',s)
        q={'question_id':'DEMO-Q001','level':1,'display_text':'我喜欢学习中文。','tokens':[{'c':ch,'py':py} for ch,py in zip('我喜欢学习中文',['wo3','xi3','huan1','xue2','xi2','zhong1','wen2'])],'status':'published','source':'synthetic_fixture','target_recordings':6,'question_version':'demo-v1'}
        if not c.get('/api/v1/admin/questions/DEMO-Q001',headers=headers).is_success:write('questions',q)
        stream=io.BytesIO()
        with wave.open(stream,'wb') as wav:
            wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(16000);wav.writeframes(b'\0\0'*32000)
        digest=c.post('/api/v1/admin/audio',headers=headers,content=stream.getvalue()).json()['sha256']
        for i,status in enumerate(['completed','pending','processing','failed']):
            d={'status':status,'errors':[],'model_version':'constructed-ui-fixture'}
            if status=='completed':d['errors']=[{'type':'tone','char_index':1,'actual':'xi1'},{'type':'substitution','char_index':3,'actual':'shue2'},{'type':'omission','char_index':5},{'type':'insertion','boundary_index':7,'actual':'a5'}]
            write('recordings',{'recording_id':f'DEMO-R00{i+1}','speaker_id':s['speaker_id'],'question_id':q['question_id'],'practice_session_id':'DEMO-P001','take_no':i+1,'recorded_at':'2026-11-25T10:00:00+08:00','question_snapshot':q,'wav_sha256':digest,'original_sha256':digest,'data_source':'synthetic_fixture','diagnosis':d,'note':'界面测试：合成静音，人工构造偏误，不代表算法效果'})

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--port',type=int,default=8791)
    ap.add_argument('--proposition-source',type=Path,default=ROOT/'02_命题端/当前开发')
    ap.add_argument('--student-source',type=Path,default=ROOT/'01_学生端/当前开发')
    ap.add_argument('--data-dir',type=Path,default=HERE.parent/'local-data/portal-demo')
    ap.add_argument('--enable-diagnosis',action='store_true',help='实际模型已配置时启用学生算法；默认明确标记未配置，不生成模拟结果')
    ap.add_argument('--without-fixtures',action='store_true',help='新建干净演示环境，不生成构造录音或构造诊断；仅保留实际上传的结果')
    ap.add_argument('--enable-email-verification',action='store_true',help='通过SMTP发送真实验证邮件，配置缺失时拒绝启动且不返回开发验证链接')
    ap.add_argument('--email-config-file',type=Path,help='仓库外600权限的SMTP私密JSON文件；不要把授权码写入命令行')
    args=ap.parse_args()
    mail_env=email_environment(args.enable_email_verification,args.email_config_file,args.student_source.resolve())
    root=args.data_dir.resolve();root.mkdir(parents=True,exist_ok=True)
    marker=root/'DEMO_ONLY'
    if not marker.exists() and any(root.iterdir()):raise SystemExit('拒绝使用已有的非演示目录，请指定新的空目录')
    marker.write_text('Only synthetic fixtures and explicitly submitted local test data.\n',encoding='utf-8')
    try:check_ports_available([args.port,args.port+1,args.port+2])
    except OSError as error:raise SystemExit(f'演示端口无法监听：{error}')
    (root/'demo-profile.json').write_text(json.dumps({
        'email_verification_enabled':args.enable_email_verification,
        'diagnosis_enabled':args.enable_diagnosis,
        'fixtures_enabled':not args.without_fixtures,
        'tone_report':os.environ.get('TONE_REPORT','off'),
        'tone_evidence':os.environ.get('TONE_EVIDENCE','0'),
    },ensure_ascii=False,indent=2),encoding='utf-8')
    token_file=root/'access-token.txt'
    token=private_token(token_file)
    proposition_token=private_token(root/'proposition-token.txt')
    student_token=private_token(root/'student-sync-token.txt')
    student_stats_token=private_token(root/'student-stats-token.txt')
    account_token=private_token(root/'student-account-token.txt')
    env={**without_mail_settings(os.environ),'ADMIN_TOKEN':token,'ADMIN_ACTOR':'本机演示管理员','ADMIN_DATA_DIR':str(root/'management'),'PORTAL_DEMO':'1','ADMIN_PUBLIC_ORIGIN':f'http://127.0.0.1:{args.port}','STUDENT_BASE_URL':f'http://127.0.0.1:{args.port+1}','PROPOSITION_BASE_URL':f'http://127.0.0.1:{args.port+2}'}
    # A demo must not inherit production identities, SMTP or secure-cookie configuration.
    for key in ['ADMIN_AUTH_FILE','ADMIN_COOKIE_SECURE','PROPOSITION_SERVICE_TOKEN','SMTP_HOST','SMTP_USER','SMTP_PASSWORD','SMTP_FROM']:env.pop(key,None)
    env['PROPOSITION_SERVICE_TOKEN']=proposition_token
    env['ANNOTATION_INTEGRATION']='1' if (args.proposition_source/'backend/annotations.py').exists() else '0'
    env['ANNOTATION_DATA_DIR']=str(root/'annotation-data')
    env['STUDENT_STATS_TOKEN']=student_stats_token
    env['STUDENT_ACCOUNT_TOKEN']=account_token
    env['PORTAL_FIXTURES']='0' if args.without_fixtures else '1'
    os.environ.update({k:env[k] for k in ['ADMIN_TOKEN','ADMIN_ACTOR','ADMIN_DATA_DIR','PORTAL_DEMO','ADMIN_PUBLIC_ORIGIN','STUDENT_BASE_URL','PROPOSITION_BASE_URL']})
    os.environ.pop('ADMIN_AUTH_FILE',None)
    if not args.without_fixtures:seed(root/'management',token)
    student=root/'student';prop=root/'proposition'
    copy_source(args.student_source.resolve(),student);copy_source(args.proposition_source.resolve(),prop)
    log=(root/'services.log').open('a')
    student_env={**env,'APP_ENV':'development','PUBLIC_BASE_URL':f'http://127.0.0.1:{args.port}','PRIVACY_VERSION':'local-demo-only',
                 'STUDENT_SOURCE_ID':'student-demo','STUDENT_SERVICE_TOKEN':student_token,'STUDENT_DATA_SOURCE':'authorized_test',
                 'STUDENT_DATA_DIR':str(root/'student-data'),'STUDENT_AUDIO_DIR':str(root/'student-audio'),
                 'STUDENT_DIAGNOSIS_ENABLED':'1' if args.enable_diagnosis else '0'}
    for key in ['ADMIN_TOKEN','ADMIN_ACTOR','ADMIN_DATA_DIR','PROPOSITION_SERVICE_TOKEN','PROPOSITION_READER_TOKEN']:
        student_env.pop(key,None)
    student_env.update(mail_env)
    run(['-m','app.init_db'],student/'backend',student_env,log)
    prop_env={**env,'BANK_DB':str(root/'question-bank.db')}
    for key in ['ADMIN_TOKEN','ADMIN_ACTOR','ADMIN_DATA_DIR','STUDENT_SERVICE_TOKEN','STUDENT_STATS_TOKEN','STUDENT_ACCOUNT_TOKEN']:
        prop_env.pop(key,None)
    if (prop/'scripts/bootstrap_db.py').exists():
        run(['scripts/bootstrap_db.py','--db',prop_env['BANK_DB']],prop,prop_env,log)
    else:
        run(['backend/init_db.py'],prop,prop_env,log)
        for level in range(1,8):
            if (prop/f'banks/level{level}/final.json').exists():run(['backend/import_bank.py','--level',str(level)],prop,prop_env,log)
    processes=[]
    try:
        for cwd,module,port,service_env in [(student/'backend','app.main:app',args.port+1,student_env),(prop,'backend.main:app',args.port+2,prop_env),(BACKEND,'app:create_app',args.port,env)]:
            cmd=[sys.executable,'-m','uvicorn',module,'--host','127.0.0.1','--port',str(port)]
            if cwd==BACKEND:cmd.append('--factory')
            processes.append(subprocess.Popen(cmd,cwd=cwd,env=service_env,stdout=log,stderr=subprocess.STDOUT))
        import httpx
        deadline=time.monotonic()+60
        while True:
            if any(p.poll() is not None for p in processes):raise SystemExit('服务启动失败，请检查 services.log')
            try:
                with httpx.Client(timeout=1,trust_env=False) as client:
                    for port,path in [(args.port,'/api/health'),(args.port+1,'/api/health'),(args.port+2,'/api/levels')]:
                        client.get(f'http://127.0.0.1:{port}{path}').raise_for_status()
                break
            except httpx.HTTPError:
                if time.monotonic()>deadline:raise SystemExit('服务启动超时，请检查 services.log')
                time.sleep(.2)
        print(f'系统入口: http://127.0.0.1:{args.port}/blue/',flush=True)
        with httpx.Client(base_url=f'http://127.0.0.1:{args.port+2}',timeout=90,trust_env=False,
                          headers={'Authorization':'Bearer '+proposition_token}) as client:
            results=[]
            for level in range(1,8):
                response=client.post('/api/pipeline/publish',json={'level':level},
                                     headers={'Idempotency-Key':secrets.token_urlsafe(24)})
                results.append({'level':level,'http_status':response.status_code,'result':response.json()})
            (root/'question-publish-results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            failed=[r['level'] for r in results if r['http_status']>=400]
            print('题库发布门禁：'+('全部等级通过' if not failed else '未通过等级 '+str(failed)+'；保留真实缺口，请在命题工作区处理'),flush=True)
        worker_env={**env,'STUDENT_SERVICE_TOKEN':student_token}
        worker_env.pop('STUDENT_ACCOUNT_TOKEN',None)
        processes.append(subprocess.Popen([sys.executable,str(HERE/'demo_sync.py'),
            '--admin',f'http://127.0.0.1:{args.port}',
            '--student',f'http://127.0.0.1:{args.port+1}',
            '--proposition',f'http://127.0.0.1:{args.port+2}',
            '--data-dir',str(root)],cwd=HERE,env=worker_env,stdout=log,stderr=subprocess.STDOUT))
        print('自动学生同步与覆盖回写已启动，每2秒重试；状态见 integration-status.json',flush=True)
        print(f'管理访问令牌保存在本机文件：{token_file}',flush=True)
        print('Ctrl+C 停止三个服务及同步任务。本机数据链路测试不代表真实算法效果或正式部署验收。',flush=True)
        while all(p.poll() is None for p in processes):time.sleep(1)
        raise SystemExit('某个服务退出，请检查 services.log')
    except KeyboardInterrupt:pass
    finally:
        for p in processes:
            if p.poll() is None:p.terminate()
        for p in processes:
            try:p.wait(timeout=10)
            except subprocess.TimeoutExpired:p.kill()
        log.close()

if __name__=='__main__':main()
