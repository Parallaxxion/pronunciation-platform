"""Verify fresh isolated local services using an explicitly supplied test WAV."""
import argparse,concurrent.futures,hashlib,json,secrets,sys,time,uuid,wave
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
import httpx

def run(a):
    u=urlsplit(a.base);root=a.root.resolve()
    if u.scheme!='http' or u.hostname!='127.0.0.1' or not u.port or u.port<8950 or u.path or u.query or u.fragment or u.username:
        raise ValueError('Dedicated local test URL required')
    if not (root/'DEMO_ONLY').is_file():raise ValueError('Isolated demo required')
    if not 1 <= a.users <= 16:raise ValueError('Use 1..16 isolated test users')
    if a.expected_model not in ('openai_whisper:small','whisper:small'):raise ValueError('Explicit supported model identity required')
    import psutil
    launchers=[p.info['cmdline'] for p in psutil.process_iter(['cmdline']) if any(str(v).endswith('run_demo.py') for v in p.info['cmdline'] or []) and str(root) in (p.info['cmdline'] or [])]
    if len(launchers)!=1 or '--enable-email-verification' in launchers[0] or '--enable-diagnosis' not in launchers[0]:raise ValueError('Fresh actual-ASR/no-SMTP launcher required')
    cmd=launchers[0]
    if '--port' not in cmd or cmd[cmd.index('--port')+1]!=str(u.port):raise ValueError('Port mismatch')
    token=(root/'access-token.txt').read_text().strip();checks=[]
    def check(condition,name):
        if not condition:raise AssertionError(name)
        checks.append(name)
    admin=httpx.Client(base_url=a.base,headers={'Authorization':'Bearer '+token},trust_env=False,timeout=30)
    check(admin.get('/api/v1/admin/statistics').json()['recording_count']==0,'fresh_recordings')
    check(admin.get('/api/portal/student-statistics').json()['registered_user_total']==0,'fresh_users')
    cfg=admin.get('/api/portal/config').json();check(cfg['mode']=='isolated_demo' and cfg['fixtures_enabled'] is False,'fixture_free')
    with wave.open(str(a.wav)) as w: duration=round(w.getnframes()/w.getframerate()*1000)
    audio=a.wav.read_bytes();sp='/gateway/student/api';clients=[]
    def register():
        c=httpx.Client(base_url=a.base,headers={'Origin':a.base},trust_env=False,timeout=40)
        account={'email':uuid.uuid4().hex+'@example.com','password':secrets.token_urlsafe(24),'nationality':'Test','native_language':'English','chinese_level':1,'consent':True}
        r=c.post(sp+'/auth/register',json=account);r.raise_for_status()
        v=parse_qs(urlsplit(r.json()['dev_verify_url']).fragment)['verify'][0]
        c.post(sp+'/auth/verify-email',json={'token':v}).raise_for_status()
        c.post(sp+'/auth/login',json=account).raise_for_status();clients.append(c);return c
    for _ in range(a.users):register()
    def flow(c):
        q=c.post(sp+'/questions/select',json={'question_id':'L1-012'});q.raise_for_status();q=q.json()
        fields={'practice_session_id':q['practice_session_id'],'client_recording_id':str(uuid.uuid4()),'recorded_at':datetime.now(timezone.utc).isoformat(),'duration_ms':str(duration),'device_info':'{"source":"explicit-synthetic-acceptance"}'}
        t=time.monotonic();r=c.post(sp+'/recordings',data=fields,files={'audio':('synthetic.wav',audio,'audio/wav')});r.raise_for_status();r=r.json();lat=time.monotonic()-t
        again=c.post(sp+'/recordings',data=fields,files={'audio':('synthetic.wav',audio,'audio/wav')});again.raise_for_status()
        assert again.json()['recording_id']==r['recording_id'] and again.json()['duplicate']
        assert c.get(sp+'/questions/published',params={'level':1,'q':'L1-012'}).json()['total']==0
        assert c.post(sp+'/questions/select',json={'question_id':'L1-012'}).status_code==409
        assert c.get(sp+'/recordings').json()['total']==1
        return r['recording_id'],lat,q,t
    t=time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.users) as pool:rows=list(pool.map(flow,clients))
    check(len({r[0] for r in rows})==a.users,'users_upload_idempotency_completion_exclusion')
    for i,c in enumerate(clients):
        if a.users>1:check(c.get(sp+'/recordings/'+rows[(i+1)%a.users][0]+'/audio').status_code==404,'cross_account_audio_denied_'+str(i))
        check(c.get(sp+'/recordings/'+rows[i][0]+'/diagnosis').status_code==200,'own_student_diagnosis_access_'+str(i))
    deadline=time.monotonic()+180;managed=[];completion_observed={}
    while time.monotonic()<deadline:
        managed=[admin.get('/api/v1/admin/recordings/'+r[0]) for r in rows]
        for row,response in zip(rows,managed):
            if response.status_code==200 and response.json().get('diagnosis',{}).get('status')=='completed':
                completion_observed.setdefault(row[0],time.monotonic()-row[3])
        if len(completion_observed)==a.users:break
        time.sleep(.25)
    check(all(r.status_code==200 and r.json().get('diagnosis',{}).get('status')=='completed' for r in managed),'actual_diagnoses_complete')
    for response,(_,_,q,_) in zip(managed,rows):
        record=response.json();check(record['question_snapshot']['question_version']==q['question_version'],'frozen_question_version')
        check(record['diagnosis']['model_version'].split('+',1)[0]==a.expected_model,'actual_model_version')
        sound=admin.get('/api/v1/admin/recordings/'+record['recording_id']+'/audio');sound.raise_for_status()
        check(sound.content[:4]==b'RIFF','protected_audio_readable')
    deadline=time.monotonic()+40
    while time.monotonic()<deadline:
        stats=admin.get('/api/v1/admin/statistics').json();cover=admin.get('/gateway/proposition/api/statistics').json()
        if stats['recording_count']==cover['rec_count_total']==a.users:break
        time.sleep(1)
    check(stats['recording_count']==cover['rec_count_total']==a.users,'coverage_equals_recordings')
    package=admin.get('/api/v1/admin/export');package.raise_for_status();z=root/'verified-export.zip';z.write_bytes(package.content)
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
    from verify_export import verify
    checked=verify(z);check(checked['ok'] and checked['recording_count']==a.users,'export_audio_metadata_annotations_checksums')
    report={'date':datetime.now(timezone.utc).date().isoformat(),'scope':'fresh_loopback_concurrent_users_actual_ASR_explicit_test_WAV','checks':checks,'passed':len(checks),'elapsed_s':round(time.monotonic()-t,3),'upload_seconds':[round(r[1],3) for r in rows],'audio_duration_ms':duration,'audio_sha256':hashlib.sha256(audio).hexdigest(),'recordings':a.users,'model':a.expected_model,'completion_observed_seconds':[round(completion_observed[r[0]],3) for r in rows],'timing_note':'Upper bound observed by management polling after upload checks; includes synchronization, not model-only inference','excluded':['human_accuracy','microphone','public_https','long_soak']}
    a.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');print(json.dumps(report,ensure_ascii=False))
    for c in clients:c.close()
    admin.close()
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base',required=True);p.add_argument('--root',type=Path,required=True);p.add_argument('--wav',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--users',type=int,default=4);p.add_argument('--expected-model',choices=['openai_whisper:small','whisper:small'],default='openai_whisper:small');run(p.parse_args())
