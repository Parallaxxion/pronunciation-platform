"""Exercise real HTTP services in run_demo.py's isolated loopback environment only."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import secrets
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit, parse_qs
import uuid
import wave
import zipfile

import httpx


def run(base, token_file, output):
    if urlsplit(base).hostname not in {'127.0.0.1', 'localhost', '::1'}:
        raise SystemExit('仅允许本机独立联调环境')
    report = {'run_at': datetime.now(timezone.utc).isoformat(), 'scope': 'isolated_loopback_http',
              'management': [], 'student': [], 'proposition': [], 'integration': [],
              'excluded': ['真实录音算法效果', '麦克风设备', '跨浏览器与手机', '正式 HTTPS 部署']}
    with httpx.Client(base_url=base, timeout=90, trust_env=False, headers={'Origin': base}) as c:
        assert c.get('/api/portal/config').json()['mode'] == 'isolated_demo', '拒绝操作非演示库'
        def ok(method, path, **kwargs):
            r = c.request(method, path, **kwargs)
            if not r.is_success:
                raise AssertionError(f'{method} {path}: {r.status_code} {r.text[:250]}')
            return r
        def write(method, path, data=None):
            return ok(method, '/api/v1/admin/' + path,
                      headers={'Idempotency-Key': str(uuid.uuid4())}, json=data).json()
        def passed(area, name):
            report[area].append({'check': name, 'result': 'pass'})
            print(f'PASS {area}: {name}', flush=True)

        assert c.get('/api/v1/admin/statistics').status_code == 401
        token = token_file.read_text(encoding='utf-8').strip()
        ok('POST', '/api/session', headers={'Authorization': 'Bearer ' + token})
        assert 'admin_session' in c.cookies
        passed('management', '未登录拦截与 HttpOnly 管理会话登录')
        for path in ['/', '/?theme=senior', '/workspace', '/static/auth.html', '/web/app.mjs', '/web/senior.css', '/web/session.mjs', '/web/proposition.mjs']:
            ok('GET', path)
        passed('management', '双风格资源与邮箱验证入口')
        old = ok('GET', '/api/v1/admin/recordings/DEMO-R001').json()
        updated = write('PUT', 'recordings/DEMO-R001', {'expected_version': old['version'], 'note': 'HTTP QA: synthetic fixture'})
        assert updated['item']['version'] > old['version']
        conflict = c.put('/api/v1/admin/recordings/DEMO-R001', headers={'Idempotency-Key': str(uuid.uuid4())},
                         json={'expected_version': old['version'], 'note': 'stale'})
        assert conflict.status_code == 409
        action = ok('GET', '/api/v1/admin/actions?limit=1').json()['items'][0]
        write('POST', f"actions/{action['id']}/undo")
        restored = ok('GET', '/api/v1/admin/recordings/DEMO-R001').json()
        assert restored['note'] == old['note']
        passed('management', '核查备注、旧版本冲突与撤销恢复')
        n = ok('GET', '/api/v1/admin/statistics').json()['recording_count']
        deleted = write('DELETE', 'recordings/DEMO-R001', {'expected_version': restored['version']})
        assert ok('GET', '/api/v1/admin/statistics').json()['recording_count'] == n - 1
        write('POST', 'recordings/DEMO-R001/restore', {'expected_version': deleted['item']['version']})
        assert ok('GET', '/api/v1/admin/statistics').json()['recording_count'] == n
        passed('management', '软删除、恢复与统计一致')
        audio = ok('GET', '/api/v1/admin/recordings/DEMO-R001/audio')
        assert audio.content[:4] == b'RIFF'
        partial = ok('GET', '/api/v1/admin/recordings/DEMO-R001/audio', headers={'Range': 'bytes=0-43'})
        assert partial.status_code == 206 and len(partial.content) == 44
        passed('management', '受保护音频与 Range 分段回放')
        archive = ok('GET', '/api/v1/admin/export').content
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            checksums = json.loads(z.read('checksums.json'))
            assert checksums and all(hashlib.sha256(z.read(path)).hexdigest() == digest for path, digest in checksums.items())
            assert json.loads(z.read('export.json'))['recording_count'] == n
        passed('management', '完整导出、逐文件 SHA256 和统计条数')

        registered_before=ok('GET','/api/portal/student-statistics').json()
        assert registered_before['scope']=='current_student_database' and registered_before['data_source']=='authorized_test'
        sp = '/gateway/student'
        email = f'qa-{uuid.uuid4().hex[:12]}@example.com'
        password = secrets.token_urlsafe(20)
        reg = ok('POST', sp + '/api/auth/register', json={'email': email, 'password': password,
                   'nationality': 'Synthetic QA', 'native_language': 'Synthetic QA', 'chinese_level': 1, 'consent': True}).json()
        registered_after=ok('GET','/api/portal/student-statistics').json()
        assert registered_after['registered_user_total']==registered_before['registered_user_total']+1
        assert registered_after['verified_user_total']==registered_before['verified_user_total']
        assert 'dev_verify_url' in reg, '只允许无 SMTP 的本机测试验证'
        assert c.post(sp + '/api/auth/login', json={'email': email, 'password': password}).status_code == 403
        verification = parse_qs(urlsplit(reg['dev_verify_url']).fragment)['verify'][0]
        ok('POST', sp + '/api/auth/verify-email', json={'token': verification})
        ok('POST', sp + '/api/auth/login', json={'email': email, 'password': password})
        assert ok('GET', sp + '/api/auth/me').json()['anonymous_id']
        verified_after=ok('GET','/api/portal/student-statistics').json()
        assert verified_after['verified_user_total']==registered_before['verified_user_total']+1
        passed('student','真实用户表注册总数与邮箱验证数同步，测试库口径明确')
        passed('student', '注册、未验证拦截、开发邮箱验证、学生会话')
        q = ok('GET', sp + '/api/questions/next?level=1').json()
        qbefore = ok('GET','/gateway/proposition/api/questions/'+q['id']).json()
        count_before = qbefore['rec_count']
        admin_count_before = ok('GET','/api/v1/admin/recordings').json()['total']
        assert q['practice_session_id'] and q['tokens']
        stream = io.BytesIO()
        with wave.open(stream, 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b'\0\0' * 32000)
        fields = {'practice_session_id': q['practice_session_id'], 'client_recording_id': str(uuid.uuid4()),
                  'recorded_at': datetime.now(timezone.utc).isoformat(), 'duration_ms': '2000', 'device_info': '{"source":"synthetic-http-qa"}'}
        files = {'audio': ('synthetic.wav', stream.getvalue(), 'audio/wav')}
        first = ok('POST', sp + '/api/recordings', data=fields, files=files).json()
        second = ok('POST', sp + '/api/recordings', data=fields, files=files).json()
        assert first['status'] == 'uploaded' and first['duration_ms'] == 2000
        assert first['recording_id'] == second['recording_id'] and second['duplicate']
        assert q['question_version']
        passed('student', '真实命题取题与题面版本、合成 WAV 上传转码、重试去重')
        listing = ok('GET', sp + '/api/recordings?limit=20&offset=0').json()
        assert listing['total'] == 1 and listing['items'][0]['recording_id'] == first['recording_id']
        assert listing['items'][0]['question_version'] == q['question_version']
        own_audio = sp + '/api/recordings/' + first['recording_id'] + '/audio'
        assert ok('GET', own_audio).content[:4] == b'RIFF'
        assert ok('GET', own_audio + '?variant=original').content == stream.getvalue()
        passed('student', '服务端本人历史记录、题目版本、WAV 回放与原音频下载')
        assert c.get(sp + '/api/recordings/' + first['recording_id'] + '/diagnosis').status_code == 404
        passed('student', '统一学生入口不开放诊断结果')
        # Observe the automatic worker; this script never calls pull_student itself.
        def eventually(check, description, timeout=40):
            deadline=time.monotonic()+timeout
            last=None
            while time.monotonic()<deadline:
                try:
                    value=check()
                    if value: return value
                except (AssertionError,KeyError,httpx.HTTPError) as error:
                    last=type(error).__name__
                time.sleep(.3)
            raise AssertionError(description+' 未在时限内完成'+(' ('+last+')' if last else ''))
        rid=first['recording_id']
        def synced_recording():
            response=c.get('/api/v1/admin/recordings/'+rid)
            return response.json() if response.is_success else None
        managed=eventually(synced_recording,'学生录音自动进入管理端')
        assert managed['question_snapshot']['question_version']==q['question_version']
        assert ok('GET','/api/v1/admin/recordings/'+rid+'/audio').content[:4]==b'RIFF'
        assert ok('GET','/api/v1/admin/recordings').json()['total']==admin_count_before+1
        passed('integration','学生录音自动同步管理端、题面版本一致、受保护音频回放')
        def count_is(expected):
            row=ok('GET','/gateway/proposition/api/questions/'+q['id']).json()
            return row if row['rec_count']==expected else None
        eventually(lambda:count_is(count_before+1),'覆盖计数自动回写')
        # Give the background diagnostic state its own event; disabled models must never fabricate completion.
        managed=eventually(lambda:(row if (row:=synced_recording()) and row['diagnosis']['status']=='failed' else None),
                           '未配置模型的失败状态同步')
        reviewed=write('PUT','recordings/'+rid,{'expected_version':managed['version'],'note':'HTTP QA: synthetic pipeline only; not algorithm evidence'})['item']
        passed('integration','未配置算法明确失败；管理核查备注保存，未伪造完成或准确率')
        time.sleep(2.3)
        assert count_is(count_before+1)
        assert ok('GET','/api/v1/admin/recordings').json()['total']==admin_count_before+1
        passed('integration','重复上传、重复同步及核查备注不增加录音计数')
        removed=write('DELETE','recordings/'+rid,{'expected_version':reviewed['version']})['item']
        eventually(lambda:count_is(count_before),'软删除后绝对计数回写')
        restored=write('POST','recordings/'+rid+'/restore',{'expected_version':removed['version']})['item']
        eventually(lambda:count_is(count_before+1),'恢复后绝对计数回写')
        passed('integration','删除与恢复自动回写绝对计数，口径为已上传且未删除')
        # Resend the exact frozen version to the proposition service. It must acknowledge without adding counts.
        snapshot=write('POST','coverage/snapshots',{})['snapshot']
        proposition_base=urlsplit(base)._replace(netloc='127.0.0.1:'+str(urlsplit(base).port+2)).geturl()
        proposition_token=(token_file.parent/'proposition-token.txt').read_text(encoding='utf-8').strip()
        with httpx.Client(base_url=proposition_base,timeout=20,trust_env=False,headers={'Authorization':'Bearer '+proposition_token}) as pc:
            receipt1=pc.put('/api/v1/integration/coverage',json=snapshot).json()
            receipt2=pc.put('/api/v1/integration/coverage',json=snapshot).json()
        assert receipt1['ok'] and receipt2['ok'] and receipt2['applied'] is False and receipt2['snapshot']==snapshot
        assert count_is(count_before+1)
        passed('integration','同一覆盖快照重复提交确认幂等，不按增量累加')
        ok('POST', sp + '/api/auth/logout')
        assert c.get(sp + '/api/auth/me').status_code == 401
        assert c.get(own_audio).status_code == 401
        assert c.get(sp + '/api/recordings').status_code == 401
        passed('student', '学生登出后身份、历史记录和音频访问均失效')

        pp = '/gateway/proposition'
        pipeline_failures=[]
        for level in range(1, 8):
            row = {'level': level}
            for step in ['validate', 'stats', 'publish']:
                path = pp + '/api/pipeline/' + step
                r = c.post(path, json={'level': level}) if step == 'publish' else c.post(path, params={'level': level})
                d = r.json()
                if not r.is_success or d.get('verdict') == 'fail': pipeline_failures.append({'level':level,'step':step,'result':d})
                row[step] = {'http_status': r.status_code, **{k: d[k] for k in ['verdict', 'total', 'valid', 'invalid', 'failed_checks', 'published_count', 'detail', 'message'] if k in d}}
            report['proposition'].append(row)
            print('PROPOSITION ' + json.dumps(row, ensure_ascii=False), flush=True)
        report['proposition_pipeline_passed'] = not pipeline_failures
        report['proposition_pipeline_failures'] = pipeline_failures
        def prop_write(method,path,body):
            return ok(method,pp+path,headers={'Idempotency-Key':str(uuid.uuid4())},json=body).json()
        qid = 'QA-' + uuid.uuid4().hex[:10]
        draft={'question_id':qid,'level':1,'text':'你好，朋友。'+qid,
               'tokens':[{'c':ch,'py':py} for ch,py in zip('你好朋友',['ni3','hao3','peng2','you5'])],
               'grammar':[],'status':'draft','target_recordings':2}
        preflight=prop_write('POST','/api/questions/import',{'items':[draft],'dry_run':True})
        assert preflight['valid']==1 and preflight['dry_run']
        created=prop_write('POST','/api/questions',draft)['item']
        changed=prop_write('PUT','/api/questions/'+qid,{'expected_version':created['version'],'target_recordings':3})['item']
        conflict=c.put(pp+'/api/questions/'+qid,headers={'Idempotency-Key':str(uuid.uuid4())},json={'expected_version':created['version'],'target_recordings':4})
        assert conflict.status_code == 409
        history=ok('GET',pp+'/api/questions/'+qid+'/history').json()
        assert len(history['items'])>=2
        removed=prop_write('DELETE','/api/questions/'+qid,{'expected_version':changed['version']})['item']
        assert any(x['question_id']==qid for x in ok('GET',pp+'/api/questions?level=1&deleted=true').json()['items'])
        recovered=prop_write('POST','/api/questions/'+qid+'/restore',{'expected_version':removed['version']})['item']
        assert not recovered['deleted']
        prop_write('DELETE','/api/questions/'+qid,{'expected_version':recovered['version']})
        passed('proposition','JSON预检、新增、编辑、旧版本拒绝、历史、软删除与恢复')
        exported=ok('GET',pp+'/api/export/questions?level=1').content
        with zipfile.ZipFile(io.BytesIO(exported)) as z:
            manifest=json.loads(z.read('manifest.json'))
            for path,data in manifest['files'].items():
                assert hashlib.sha256(z.read(path)).hexdigest()==data['sha256']
            assert len(z.read('questions.jsonl').splitlines())==manifest['question_count']
        passed('proposition','完整题库ZIP、SHA256一致和题数一致')
        assert c.post('/api/session', headers={'Origin': 'https://untrusted.invalid', 'Authorization': 'Bearer ' + token}).status_code == 403
        passed('management', '跨站写入拒绝')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'Report: {output}', flush=True)
    if pipeline_failures: raise SystemExit('题库门禁尚有未通过项，已记录在报告中，不计为完整通过')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--base', default='http://127.0.0.1:8891')
    ap.add_argument('--token-file', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    args = ap.parse_args()
    run(args.base.rstrip('/'), args.token_file, args.output)
