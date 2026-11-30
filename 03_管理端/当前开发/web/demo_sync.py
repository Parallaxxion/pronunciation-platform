"""Repeat real integration jobs for run_demo's isolated local services only."""
import argparse
import json
import os
from pathlib import Path
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

BACKEND=Path(__file__).resolve().parent.parent/'backend'
sys.path.insert(0,str(BACKEND))
from integration_cli import Service
from sync_worker import pull_student, coverage_once


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--admin',required=True)
    parser.add_argument('--student',required=True)
    parser.add_argument('--proposition',required=True)
    parser.add_argument('--data-dir',required=True,type=Path)
    parser.add_argument('--interval',default=2.0,type=float)
    args=parser.parse_args()
    root=args.data_dir.resolve()
    if not (root/'DEMO_ONLY').is_file() or args.interval<1:
        raise SystemExit('需要已建立的独立演示目录和至少1秒间隔')
    if any(urlsplit(url).hostname not in {'127.0.0.1','localhost','::1'} for url in (args.admin,args.student,args.proposition)):
        raise SystemExit('演示同步仅允许本机服务')
    admin=Service(args.admin,os.environ['ADMIN_TOKEN'])
    student=Service(args.student,os.environ['STUDENT_SERVICE_TOKEN'])
    proposition=Service(args.proposition,os.environ['PROPOSITION_SERVICE_TOKEN'])
    status={'scope':'isolated_local_integration','student':{},'coverage':{}}
    previous={}
    try:
        while True:
            for name,job in [
                ('student',lambda:pull_student(admin,student,'student-demo','/api/v1/integration/changes')),
                ('coverage',lambda:coverage_once(admin,proposition,root/'coverage-proposition-v2.sqlite3')),
            ]:
                stamp=datetime.now(timezone.utc).isoformat()
                try:
                    result=job()
                    status[name]={'ok':True,'checked_at':stamp,'result':result}
                except Exception as error:
                    # Avoid placing service URLs, credentials, data or traceback into shareable status.
                    status[name]={'ok':False,'checked_at':stamp,'error_type':type(error).__name__,
                                  'message':'同步尚未确认成功，保留游标与原快照，稍后自动重试'}
                if previous.get(name) != status[name]['ok']:
                    print(name+(': ready' if status[name]['ok'] else ': waiting; see integration-status.json'),flush=True)
                    previous[name]=status[name]['ok']
            temp=root/'integration-status.tmp'
            temp.write_text(json.dumps(status,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            temp.replace(root/'integration-status.json')
            time.sleep(args.interval)
    finally:
        admin.close();student.close();proposition.close()


if __name__=='__main__':main()
