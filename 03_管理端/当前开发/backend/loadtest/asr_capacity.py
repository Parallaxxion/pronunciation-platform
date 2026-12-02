"""Bounded real OpenAI Whisper CPU queue tests on synthesized speech only.

No HTTP server, database, account, or human recording is accessed. Each tier is
a killable child process; its one shared Recognizer uses the production lock.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import wave

from common import ResourceSampler, machine, percentiles, write_json

REPO=Path(__file__).resolve().parents[4]
STUDENT=REPO/'01_学生端/当前开发/backend'
SYNTHETIC_TEXT='这是我朋友，他叫小明。'


class TimedLock:
    """Observe the existing lock; preserve mutual exclusion and exception release."""
    def __init__(self, original):
        self.original=original
        self.local=threading.local()
        self.active=0
        self.max_active=0

    def __enter__(self):
        started=time.monotonic()
        self.original.acquire()
        self.local.wait=time.monotonic()-started
        self.local.entered=time.monotonic()
        self.active+=1
        self.max_active=max(self.max_active,self.active)
        return self

    def __exit__(self,*args):
        self.local.inference=time.monotonic()-self.local.entered
        self.active-=1
        self.original.release()


def worker(args):
    if os.name=='posix':os.nice(5)
    sys.path.insert(0,str(STUDENT))
    from app.services.asr_backends import ASRConfig, _recognizer
    from app.services.diagnosis import diagnose
    cfg=ASRConfig.environment()
    if cfg.backend!='openai_whisper' or cfg.device!='cpu':
        raise ValueError('This bounded benchmark requires openai_whisper CPU')
    started=time.monotonic()
    recognizer=_recognizer(cfg)
    load_seconds=time.monotonic()-started
    # Real model, real waveform and real word timestamps. No hypothesis override.
    warm_started=time.monotonic()
    warm=diagnose(args.wav,SYNTHETIC_TEXT,config=cfg)
    warm_seconds=time.monotonic()-warm_started
    lock=TimedLock(recognizer._inference_lock)
    recognizer._inference_lock=lock
    barrier=threading.Barrier(args.concurrency)
    rows=[]
    output={'concurrency':args.concurrency,'model_load_s':round(load_seconds,4),
        'warmup_s':round(warm_seconds,4),'warmup_status':warm['status'],
        'scope':'actual_diagnose_no_hypothesis_synthetic_speech_not_accuracy', 'jobs':rows}
    write_json(args.output,output)
    def one(index):
        barrier.wait(timeout=10)
        start=time.monotonic()
        try:
            result=diagnose(args.wav,SYNTHETIC_TEXT,config=cfg)
            return {'index':index,'completed':result['status'] in ('done','completed'),
                'elapsed_s':time.monotonic()-start,'queue_wait_s':lock.local.wait,
                'inference_s':lock.local.inference,'model_version':result['model_version'],
                'recognized_sha256':hashlib.sha256(result['recognized_text'].encode()).hexdigest(),
                'error_count':len(result['errors']),'tone_evidence_count':len(result['tone_evidence'])}
        except Exception as exc:
            return {'index':index,'completed':False,'elapsed_s':time.monotonic()-start,
                'error_type':type(exc).__name__}
    start=time.monotonic()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures=[pool.submit(one,index) for index in range(args.concurrency)]
        # Completion callbacks persist partial evidence even before a hard limit.
        output_lock=threading.Lock()
        def finished(future):
            row=future.result()
            with output_lock:
                rows.append(row)
                write_json(args.output,output)
        for future in futures:future.add_done_callback(finished)
        for future in futures:future.result()
    elapsed=time.monotonic()-start
    output.update({'batch_s':round(elapsed,4),'completed':sum(r['completed'] for r in rows),
        'failed':sum(not r['completed'] for r in rows),'throughput_jobs_per_s':round(len(rows)/elapsed,4),
        'end_to_end':percentiles([r['elapsed_s'] for r in rows]),
        'queue_wait':percentiles([r['queue_wait_s'] for r in rows if 'queue_wait_s' in r]),
        'model_inference':percentiles([r['inference_s'] for r in rows if 'inference_s' in r]),
        'max_active_shared_model':lock.max_active})
    write_json(args.output,output)


def main(args):
    root=args.root.resolve()
    if '私有运行证据' not in root.parts or not root.name.startswith('asr-load-') or root.exists():
        raise ValueError('A new private asr-load directory is required')
    root.mkdir(parents=True,mode=0o700)
    sys.path.insert(0,str(STUDENT))
    from app.services.audio import to_wav
    aiff=root/'synthetic-voice.aiff'; wav=root/'synthetic-voice.wav'
    subprocess.run(['/usr/bin/say','-v','Tingting','-r','180','-o',str(aiff),SYNTHETIC_TEXT],check=True,timeout=30)
    to_wav(aiff,wav)
    aiff.chmod(0o600);wav.chmod(0o600)
    with wave.open(str(wav),'rb') as audio:
        duration=audio.getnframes()/audio.getframerate()
    report={'started_at':datetime.now(timezone.utc).isoformat(),'machine':machine(),
        'scope':'independent_process_actual_whisper_small_cpu_synthetic_speech',
        'sample':{'source':'macOS_say_Tingting','duration_seconds':round(duration,3),
            'sample_rate':16000,'channels':1,'sample_width':2,
            'sha256':hashlib.sha256(wav.read_bytes()).hexdigest()},
        'configuration':{'tiers':args.tiers,'cpu_threads':4,'tone_evidence':True,'tone_report':'off',
            'stage_timeout_s':args.stage_timeout,'queue_slo_p95_s':30,'available_memory_guard_gib':2,
            'rss_guard_gib':5},'stages':[],
        'excluded':['human speech accuracy','HTTP service saturation','long recordings','GPU','long soak']}
    env={key:value for key,value in os.environ.items() if not key.startswith('SMTP_')}
    env.update({'ASR_BACKEND':'openai_whisper','ASR_MODEL':'small','ASR_DEVICE':'cpu','ASR_CPU_THREADS':'4',
        'OMP_NUM_THREADS':'4','MKL_NUM_THREADS':'4','TONE_EVIDENCE':'1','TONE_REPORT':'off',
        'NUMBA_CACHE_DIR':str(root/'numba-cache')})
    for tier in args.tiers:
        output=root/f'tier-{tier}.json'; log=root/f'tier-{tier}.log'
        with log.open('w') as stream:
            log.chmod(0o600)
            proc=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--worker',
                '--concurrency',str(tier),'--wav',str(wav),'--output',str(output)],
                env=env,stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
            start=time.monotonic();stop_reason=None
            with ResourceSampler(proc.pid) as monitor:
                while proc.poll() is None:
                    if time.monotonic()-start>args.stage_timeout:stop_reason='stage_hard_timeout'
                    if monitor.limit_reason:stop_reason=monitor.limit_reason
                    if stop_reason:
                        os.killpg(proc.pid,signal.SIGTERM)
                        try:proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGKILL);proc.wait()
                        break
                    time.sleep(.25)
                result=json.loads(output.read_text()) if output.exists() else {'concurrency':tier,'jobs':[]}
                result.update({'process_exit':proc.returncode,'resources':monitor.summary(),
                    'wall_with_load_warmup_s':round(time.monotonic()-start,3),'stop_reason':stop_reason})
        report['stages'].append(result)
        write_json(root/'asr-capacity.json',report)
        print(json.dumps({'concurrency':tier,'completed':result.get('completed'),
            'p95_ms':result.get('end_to_end',{}).get('p95_ms'),
            'queue_p95_ms':result.get('queue_wait',{}).get('p95_ms'),
            'exit':result['process_exit'],'stop_reason':stop_reason}),flush=True)
        if (stop_reason or proc.returncode!=0 or result.get('failed')
                or result.get('end_to_end',{}).get('p95_ms',float('inf'))>30000):
            report['stop_reason']=stop_reason or 'error_or_30_second_completion_slo_breach'
            break
    else:report['stop_reason']='safety_tier_limit_reached_not_capacity_maximum'
    report['completed_at']=datetime.now(timezone.utc).isoformat()
    write_json(root/'asr-capacity.json',report)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path)
    parser.add_argument('--tiers',type=lambda s:[int(x) for x in s.split(',')],default=[1,2,4,8,16])
    parser.add_argument('--stage-timeout',type=float,default=120)
    parser.add_argument('--worker',action='store_true')
    parser.add_argument('--concurrency',type=int)
    parser.add_argument('--wav',type=Path)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if args.worker:
        if not args.concurrency or not 1<=args.concurrency<=16 or not args.wav or not args.output:
            parser.error('Worker requires concurrency 1..16, synthetic WAV and private output')
        worker(args)
    else:
        if not args.root or not args.tiers or args.tiers!=sorted(set(args.tiers)) or min(args.tiers)<1 or max(args.tiers)>16:
            parser.error('Use a new root and increasing concurrency tiers in 1..16')
        main(args)
