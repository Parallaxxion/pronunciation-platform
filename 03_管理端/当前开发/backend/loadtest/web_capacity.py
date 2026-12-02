"""Real HTTP load, synthetic accounts/audio, disabled ASR; fresh isolated demo only."""
import argparse
import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import secrets
import time
from urllib.parse import parse_qs, urlsplit
import uuid
import wave

import httpx
import psutil

from common import ResourceSampler, machine, percentiles, write_json


def validate_target(base, root):
    parsed = urlsplit(base)
    if (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or parsed.path
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.port is None or not 8950 <= parsed.port <= 65000):
        raise ValueError('Only a dedicated loopback test port >=8950 is allowed')
    root = Path(root).resolve()
    if '私有运行证据' not in root.parts or not root.name.startswith('web-load-'):
        raise ValueError('Explicit private web-load directory required')
    if not (root/'DEMO_ONLY').is_file() or (root/'LOADTEST_STARTED').exists():
        raise ValueError('Fresh isolated demo marker required; no repeats on existing data')
    matches = []
    for process in psutil.process_iter(['pid', 'cmdline']):
        command = process.info['cmdline'] or []
        if any(arg.endswith('run_demo.py') for arg in command) and str(root) in command:
            if '--port' not in command or command[command.index('--port')+1] != str(parsed.port):
                raise ValueError('URL port must match the isolated launcher')
            matches.append(process.info['pid'])
    if len(matches) != 1:
        raise ValueError('Exactly one run_demo launcher for the test directory required')
    return root, matches[0]


def audio_bytes(seconds=2):
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000)
        wav.writeframes(b'\0\0' * int(16000*seconds))
    return stream.getvalue()


async def run(args):
    root, pid = validate_target(args.base, args.root)
    token = (root/'access-token.txt').read_text(encoding='utf-8').strip()
    report = {'started_at': datetime.now(timezone.utc).isoformat(), 'machine': machine(),
        'scope': 'fresh_loopback_http_synthetic_accounts_and_audio_no_asr_no_smtp',
        'configuration': {'tiers':args.tiers, 'rounds':args.rounds, 'request_timeout_s':args.timeout,
            'stage_timeout_s':args.stage_timeout, 'audio_seconds':2, 'audio_bytes':64044,
            'slo':{'login_p95_ms':2000,'question_p95_ms':2000,'upload_p95_ms':5000,'unexpected_error_rate':0},
            'stop': 'stop after first SLO breach, unexpected error, stage timeout or resource guard'},
        'stages':[], 'excluded':['browser rendering','microphone','WAN latency','SMTP','real ASR','long soak'],
        'credentials_written':False}
    records = []
    counters = Counter()
    async with httpx.AsyncClient(base_url=args.base, timeout=args.timeout, trust_env=False,
            headers={'Authorization':'Bearer '+token}) as admin:
        config = (await admin.get('/api/portal/config')).json()
        counts = (await admin.get('/api/v1/admin/statistics')).json()
        users = (await admin.get('/api/portal/student-statistics')).json()
        if config.get('mode')!='isolated_demo' or config.get('fixtures_enabled') or counts.get('recording_count')!=0 or users.get('registered_user_total')!=0:
            raise RuntimeError('Fresh, empty, fixture-free test services required')
        # Ensure no real email configuration: this exact launcher omits email flags.
        command = psutil.Process(pid).cmdline()
        if '--enable-email-verification' in command or '--enable-diagnosis' in command:
            raise RuntimeError('Web phase must disable real mail and diagnosis')
        (root/'LOADTEST_STARTED').write_text('HTTP load test; synthetic data only.\n',encoding='utf-8')
        (root/'LOADTEST_STARTED').chmod(0o600)
        report['preflight']={'empty_users':True,'empty_recordings':True,'fixtures':False,'smtp':False,'asr':False}
        accounts = []
        with ResourceSampler(pid) as monitor:
            # Registration is setup, sequential and excluded from login capacity.
            for index in range(max(args.tiers)):
                if monitor.limit_reason:
                    raise RuntimeError(monitor.limit_reason)
                client = httpx.AsyncClient(base_url=args.base,timeout=args.timeout,trust_env=False,
                    headers={'Origin':args.base},limits=httpx.Limits(max_connections=2,max_keepalive_connections=2))
                email=f'load-{uuid.uuid4().hex}@example.com'; password=secrets.token_urlsafe(20)
                response=await client.post('/gateway/student/api/auth/register',json={
                    'email':email,'password':password,'nationality':'Synthetic load test',
                    'native_language':'Synthetic load test','chinese_level':1,'consent':True})
                response.raise_for_status()
                link=response.json().get('dev_verify_url')
                if not link:
                    raise RuntimeError('No local verification URL; abort without requesting mail')
                verification=parse_qs(urlsplit(link).fragment)['verify'][0]
                response=await client.post('/gateway/student/api/auth/verify-email',json={'token':verification})
                response.raise_for_status()
                accounts.append({'client':client,'email':email,'password':password,'recordings':set()})
            report['setup_accounts']=len(accounts)

            async def request(account, stage, operation, method, path, expected=200, **kwargs):
                started=time.monotonic(); status=None; error=None; data=None
                try:
                    response=await account['client'].request(method,path,**kwargs)
                    status=response.status_code
                    if status!=expected:
                        error=f'HTTP_{status}'
                    else:
                        data=response.json() if response.headers.get('content-type','').startswith('application/json') else None
                except (httpx.HTTPError,ValueError) as exc:
                    error=type(exc).__name__
                sample={'stage':stage,'operation':operation,'elapsed_s':time.monotonic()-started,
                    'status':status,'error':error}
                records.append(sample)
                if error:raise RuntimeError(error)
                return data

            wav=audio_bytes()
            async def flow(account,index,stage,round_number):
                login=await request(account,stage,'login','POST','/gateway/student/api/auth/login',
                    json={'email':account['email'],'password':account['password']})
                page=await request(account,stage,'published_questions','GET','/gateway/student/api/questions/published?level=1&limit=5')
                question=page['items'][0]
                practice=await request(account,stage,'select_question','POST','/gateway/student/api/questions/select',
                    json={'question_id':question['id'],'question_version':question['question_version']})
                fields={'practice_session_id':practice['practice_session_id'],'client_recording_id':str(uuid.uuid4()),
                    'recorded_at':datetime.now(timezone.utc).isoformat(),'duration_ms':'2000',
                    'device_info':json.dumps({'source':'synthetic-load-test','load_stage':stage,'account_index':index})}
                files={'audio':('synthetic-silence.wav',wav,'audio/wav')}
                first=await request(account,stage,'upload','POST','/gateway/student/api/recordings',expected=201,data=fields,files=files)
                duplicate=await request(account,stage,'duplicate_upload','POST','/gateway/student/api/recordings',expected=201,data=fields,files=files)
                if first['recording_id']!=duplicate['recording_id'] or not duplicate['duplicate']:
                    raise AssertionError('duplicate_receipt_mismatch')
                account['recordings'].add(first['recording_id'])
                account['latest']=first['recording_id']
                listing=await request(account,stage,'own_history','GET','/gateway/student/api/recordings?limit=100')
                actual={r['recording_id'] for r in listing['items']}
                if actual!=account['recordings'] or listing['total']!=len(actual):
                    raise AssertionError('account_recording_ownership_or_count_mismatch')
                counters['idempotency_checked']+=1; counters['own_history_checked']+=1

            try:
                for tier in args.tiers:
                    start=time.monotonic(); before=len(records); errors=[]
                    for round_number in range(args.rounds):
                        try:
                            results=await asyncio.wait_for(asyncio.gather(*[
                                flow(account,index,tier,round_number) for index,account in enumerate(accounts[:tier])],
                                return_exceptions=True),timeout=args.stage_timeout)
                            errors.extend(type(result).__name__+':'+str(result) for result in results if isinstance(result,Exception))
                        except TimeoutError:
                            errors.append('stage_timeout');break
                        if errors or monitor.limit_reason:break
                    samples=records[before:]; groups=defaultdict(list)
                    for item in samples:groups[item['operation']].append(item)
                    metrics={op:{**percentiles([r['elapsed_s'] for r in rows]),
                        'requests':len(rows),'unexpected_errors':sum(r['error'] is not None for r in rows),
                        'http_statuses':dict(Counter(str(r['status']) for r in rows))} for op,rows in groups.items()}
                    elapsed=time.monotonic()-start
                    slo_ok=not errors and not monitor.limit_reason and all(
                        metrics.get(op,{}).get('p95_ms',float('inf'))<=limit for op,limit in
                        [('login',2000),('published_questions',2000),('select_question',2000),('upload',5000)])
                    stage={'concurrent_users':tier,'rounds':args.rounds,'elapsed_s':round(elapsed,3),
                        'requests':len(samples),'request_throughput_per_s':round(len(samples)/elapsed,3),
                        'unexpected_http_error_rate':sum(r['error'] is not None for r in samples)/max(1,len(samples)),
                        'flow_errors':errors,'metrics':metrics,'resources':monitor.summary(start),'slo_passed':slo_ok}
                    report['stages'].append(stage)
                    print(json.dumps({'tier':tier,'slo_passed':slo_ok,'elapsed_s':stage['elapsed_s'],
                        'p95_ms':{op:m['p95_ms'] for op,m in metrics.items()},'flow_errors':errors},ensure_ascii=False),flush=True)
                    write_json(args.output,report)
                    if not slo_ok:report['stop_reason']='slo_or_error_or_resource_guard';break
                else:report['stop_reason']='safety_tier_limit_reached_not_capacity_maximum'
                # Independent accounts must not read each other's recordings.
                owners=[a for a in accounts if a.get('latest')]
                for index,account in enumerate(owners):
                    if len(owners)<2:break
                    other=owners[(index+1)%len(owners)]['latest']
                    response=await account['client'].get('/gateway/student/api/recordings/'+other+'/audio')
                    if response.status_code!=404:raise AssertionError('cross_account_audio_access')
                    counters['cross_account_denied']+=1
                expected=sum(len(a['recordings']) for a in accounts)
                deadline=time.monotonic()+40
                while True:
                    stats=(await admin.get('/api/v1/admin/statistics')).json()
                    prop=(await admin.get('/gateway/proposition/api/statistics')).json()
                    if stats.get('recording_count')==expected and prop.get('rec_count_total')==expected:break
                    if time.monotonic()>deadline:break
                    await asyncio.sleep(1)
                report['consistency']={**counters,'accepted_unique_recordings':expected,
                    'management_recordings':stats.get('recording_count'),
                    'proposition_recording_count':prop.get('rec_count_total'),
                    'management_diagnosis':stats.get('by_diagnosis'),
                    'all_counts_equal':stats.get('recording_count')==prop.get('rec_count_total')==expected,
                    'diagnosis_disabled':True}
                report['resources']=monitor.summary()
                report['request_samples']=records
                report['completed_at']=datetime.now(timezone.utc).isoformat()
                write_json(args.output,report)
            finally:
                await asyncio.gather(*(a['client'].aclose() for a in accounts))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base',required=True)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--tiers',type=lambda s:[int(x) for x in s.split(',')],default=[1,5,10,20,40,80])
    parser.add_argument('--rounds',type=int,default=2)
    parser.add_argument('--timeout',type=float,default=15)
    parser.add_argument('--stage-timeout',type=float,default=90)
    args=parser.parse_args()
    if not args.tiers or args.tiers!=sorted(set(args.tiers)) or min(args.tiers)<1 or max(args.tiers)>80 or not 1<=args.rounds<=3:
        parser.error('Use increasing tiers in 1..80 and 1..3 rounds')
    asyncio.run(run(args))
