"""Private preview backup/verify/restore. Never prints credentials or record text.

SQLite snapshots are made under briefly held RESERVED locks into local staging,
then locks are released before copying to shared storage. Services stay running.
Restore only creates a NEW directory and never starts/reconfigures a service.
"""
import argparse, contextlib, datetime, hashlib, json, os, shutil, sqlite3, tempfile, time, uuid
from pathlib import Path, PurePosixPath

DATABASES=['coverage-proposition-v2.sqlite3','question-bank.db','management/management.sqlite3','student-data/student.db']
ANNOTATION_DB='annotation-data/gold.sqlite3'
def databases(root):
 return DATABASES+([ANNOTATION_DB] if (root/ANNOTATION_DB).is_file() else [])

ENV_KEYS={'STUDENT_ACCOUNT_TOKEN','ANNOTATION_INTEGRATION','ANNOTATION_DATA_DIR','ADMIN_TOKEN','ADMIN_AUTH_FILE','ADMIN_ACTOR','ADMIN_DATA_DIR','ADMIN_PUBLIC_ORIGIN','ADMIN_COOKIE_SECURE',
 'STUDENT_BASE_URL','PROPOSITION_BASE_URL','STUDENT_SERVICE_TOKEN','STUDENT_STATS_TOKEN','PROPOSITION_SERVICE_TOKEN',
 'PROPOSITION_READER_TOKEN','STUDENT_SOURCE_ID','STUDENT_DATA_SOURCE','STUDENT_DATA_DIR','STUDENT_AUDIO_DIR',
 'STUDENT_DIAGNOSIS_ENABLED','DATA_ROOT','BANK_DB','APP_ENV','PUBLIC_BASE_URL','PRIVACY_VERSION',
 'ASR_BACKEND','ASR_MODEL','ASR_DEVICE','ASR_COMPUTE_TYPE','ASR_REVISION','TONE_EVIDENCE','TONE_REPORT',
 'PYTHONPATH','PORTAL_FIXTURES','EMAIL_VERIFICATION_REQUIRED','EMAIL_VERIFICATION_PATH','OPENAI_WHISPER_MODEL_PATH','ASR_CPU_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS','NUMBA_CACHE_DIR','WHISPER_MODEL','HF_ENDPOINT','HF_HOME','HF_HUB_OFFLINE','SMTP_HOST','SMTP_PORT','SMTP_USER','SMTP_PASSWORD','SMTP_FROM'}

def sha(path):
 with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()
def read_db(path):
 con=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True);con.row_factory=sqlite3.Row;return con
def safe_name(name):
 p=PurePosixPath(name)
 if p.is_absolute() or not p.parts or any(x in ('','..','.') for x in p.parts):raise ValueError('unsafe manifest path')
 return p

def copy_private(source,target):
 if source.is_symlink() or not source.is_file():raise ValueError('missing or symlink source')
 target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
 shutil.copyfile(source,target);target.chmod(0o600)

def db_valid(path):
 with contextlib.closing(read_db(path)) as db:
  if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or db.execute('PRAGMA foreign_key_check').fetchall():
   raise ValueError('database validation failed')

def referenced_audio(folder, original_root):
 """Read only the backup snapshot, never a changing live DB."""
 files={}
 with contextlib.closing(read_db(folder/'management/management.sqlite3')) as db:
  for row in db.execute('SELECT sha256,size FROM blobs'):
   if len(row['sha256'])!=64 or any(c not in '0123456789abcdef' for c in row['sha256']):raise ValueError('invalid audio hash')
   files['management/audio/'+row['sha256']]={'sha256':row['sha256'],'bytes':row['size']}
 with contextlib.closing(read_db(folder/'student-data/student.db')) as db:
  for row in db.execute('SELECT original_path,wav_path,file_sha256 FROM recordings'):
   for variant in ('original','wav'):
    path=Path(row[variant+'_path']).resolve();allowed=(original_root/'student-audio'/variant).resolve()
    if not path.is_relative_to(allowed):raise ValueError('student audio outside preview')
    relative=path.relative_to(original_root).as_posix()
    files[relative]={'sha256':row['file_sha256'] if variant=='original' else None}
 if (folder/ANNOTATION_DB).is_file():
  with contextlib.closing(read_db(folder/ANNOTATION_DB)) as db:
   for row in db.execute('SELECT payload,status FROM annotation_tasks'):
    digest=json.loads(row['payload'])['audio_sha256']
    if len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest):raise ValueError('invalid annotation audio hash')
    name='annotation-data/audio/'+digest
    if (folder/name).is_file() or (original_root/name).is_file() or row['status']=='confirmed':files[name]={'sha256':digest}
 return files

def selected_environments(root):
 result=[]
 proc=Path('/proc')
 if not proc.exists():return result
 for path in proc.iterdir():
  if not path.name.isdigit():continue
  try:
   raw=(path/'environ').read_bytes().split(b'\0')
   env=dict(x.decode(errors='replace').split('=',1) for x in raw if b'=' in x)
  except (OSError,ValueError):continue
  if not any(env.get(k,'').startswith(str(root)+'/') for k in ('ADMIN_DATA_DIR','STUDENT_DATA_DIR','BANK_DB')):continue
  chosen={k:v for k,v in env.items() if k in ENV_KEYS}
  if chosen not in result:result.append(chosen)
 return result

@contextlib.contextmanager
def paused_writers(root):
 paths=[root/'coverage-proposition-v2.sqlite3.lock']+[root/x for x in databases(root)]
 deadline=time.monotonic()+30
 while True:
  connections=[]
  try:
   for path in paths:
    con=sqlite3.connect(path,timeout=0.15);connections.append(con);con.execute('BEGIN IMMEDIATE')
   break
  except sqlite3.OperationalError:
   for con in reversed(connections):con.rollback();con.close()
   if time.monotonic()>deadline:raise RuntimeError('could not acquire bounded snapshot locks')
   time.sleep(0.15)
 try:yield
 finally:
  for con in reversed(connections):con.rollback();con.close()

def verify(folder):
 folder=Path(folder).resolve()
 manifest=json.loads((folder/'backup-manifest.json').read_text())
 if manifest['schema']!='three-service-preview-backup-v1':raise ValueError('unknown backup schema')
 files=manifest['files']
 if not set(DATABASES).issubset(files):raise ValueError('missing databases')
 for name,info in files.items():
  safe_name(name);path=folder/name
  if path.is_symlink() or not path.is_file() or sha(path)!=info['sha256'] or path.stat().st_size!=info['bytes']:raise ValueError('file verification failed')
  if path.stat().st_mode & 0o077:raise ValueError('private file permissions are not 600')
 for name in databases(folder):db_valid(folder/name)
 for name,info in referenced_audio(folder,Path(manifest['source_root'])).items():
  if name not in files:raise ValueError('referenced audio missing')
  if info.get('sha256') and files[name]['sha256']!=info['sha256']:raise ValueError('referenced audio checksum mismatch')
  if info.get('bytes') is not None and files[name]['bytes']!=info['bytes']:raise ValueError('referenced audio size mismatch')
 return manifest

def backup(source,destination):
 source,destination=Path(source).resolve(),Path(destination).resolve()
 if not (source/'DEMO_ONLY').is_file():raise ValueError('not an isolated preview')
 if destination.exists() or destination==source or destination.is_relative_to(source):raise ValueError('destination must be new and outside preview')
 for name in DATABASES:
  if not (source/name).is_file():raise ValueError('required database absent')
 destination.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
 partial=destination.parent/('.partial-'+uuid.uuid4().hex)
 held=None
 try:
  with tempfile.TemporaryDirectory(prefix='shengcai-backup-',dir=None) as temporary:
   stage=Path(temporary);stage.chmod(0o700)
   with paused_writers(source):
    start=time.monotonic()
    for name in databases(source):
     target=stage/name;target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
     with contextlib.closing(read_db(source/name)) as live, contextlib.closing(sqlite3.connect(target)) as output:
      live.backup(output)
      output.execute("PRAGMA journal_mode=DELETE")
     target.chmod(0o600)
    held=round(time.monotonic()-start,3)
   for name,expected in referenced_audio(stage,source).items():
    copy_private(source/name,stage/name)
    if expected.get('sha256') and sha(stage/name)!=expected['sha256']:raise ValueError('source audio changed')
   for name in ('DEMO_ONLY','access-token.txt','proposition-token.txt','student-sync-token.txt','student-stats-token.txt','student-account-token.txt',
                'question-publish-results.json','integration-status.json','real-audio-acceptance-summary.json',
                'positive-recording-acceptance-c.json','deployment-summary-c.json','registration-statistics-summary.json'):
    if (source/name).is_file():copy_private(source/name,stage/name)
   for name in ('student/.env','proposition/.env'):
    if (source/name).is_file():copy_private(source/name,stage/name)
   env_path=stage/'private-service-environments.json'
   env_path.write_text(json.dumps(selected_environments(source),ensure_ascii=False,indent=2));env_path.chmod(0o600)
   files={p.relative_to(stage).as_posix():{'bytes':p.stat().st_size,'sha256':sha(p)} for p in stage.rglob('*') if p.is_file()}
   manifest={'schema':'three-service-preview-backup-v1','created_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),
     'source_root':str(source),'database_order':databases(source),'sqlite_snapshot_lock_seconds':held,
     'scope':'private_preview_data_and_credentials','files':files,
     'restore_notes':['Restore into a new local persistent directory; do not run SQLite on this backup filesystem.',
       'Restore does not copy application source or model weights. Use the matching release/runtime.',
       'Do not publish this directory: it contains real audio, registered data and service credentials.']}
   (stage/'backup-manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2));(stage/'backup-manifest.json').chmod(0o600)
   verify(stage)
   shutil.copytree(stage,partial);partial.chmod(0o700)
   for p in partial.rglob('*'):p.chmod(0o700 if p.is_dir() else 0o600)
   result=verify(partial);partial.rename(destination)
   return {'ok':True,'operation':'backup','database_count':len(databases(source)),'file_count':len(result['files']),
           'sqlite_snapshot_lock_seconds':held,'manifest_sha256':sha(destination/'backup-manifest.json'),
           'credentials_in_stdout':False,'services_stopped':False}
 except BaseException:
  if partial.exists():shutil.rmtree(partial)
  raise

def restore(source,destination):
 source,destination=Path(source).resolve(),Path(destination).resolve()
 manifest=verify(source)
 if destination.exists() or destination.is_relative_to(source):raise ValueError('restore destination must be new')
 destination.mkdir(mode=0o700,parents=True,exist_ok=False)
 try:
  for name in manifest['files']:copy_private(source/name,destination/name)
  old=Path(manifest['source_root'])
  with sqlite3.connect(destination/'student-data/student.db') as db:
   rows=db.execute('SELECT id,original_path,wav_path FROM recordings').fetchall()
   for rid,original,wav in rows:
    a=Path(original).resolve().relative_to(old);b=Path(wav).resolve().relative_to(old)
    db.execute('UPDATE recordings SET original_path=?,wav_path=? WHERE id=?',(str(destination/a),str(destination/b),rid))
  env_path=destination/'private-service-environments.json'
  if env_path.exists():
   envs=json.loads(env_path.read_text())
   for env in envs:
    for key,value in env.items():
     if value==str(old) or value.startswith(str(old)+'/'):env[key]=str(destination)+value[len(str(old)):]
   env_path.write_text(json.dumps(envs,ensure_ascii=False,indent=2));env_path.chmod(0o600)
  for name in databases(destination):db_valid(destination/name)
  for name in referenced_audio(destination,destination):
   if not (destination/name).is_file():raise ValueError('restored audio missing')
  summary={'ok':True,'operation':'restore','source_manifest_sha256':sha(source/'backup-manifest.json'),
           'database_count':len(databases(source)),'file_count':len(manifest['files']),'services_started':False,
           'recording_paths_rebased':True,'original_database_modified':False}
  (destination/'RESTORE-SUMMARY.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2));(destination/'RESTORE-SUMMARY.json').chmod(0o600)
  return summary
 except BaseException:
  shutil.rmtree(destination);raise

def main():
 os.umask(0o077)
 parser=argparse.ArgumentParser();parser.add_argument('operation',choices=['backup','verify','restore']);parser.add_argument('source');parser.add_argument('destination',nargs='?')
 args=parser.parse_args()
 if args.operation=='verify':
  m=verify(args.source);answer={'ok':True,'operation':'verify','database_count':len(databases(Path(args.source))),'file_count':len(m['files'])}
 else:
  if not args.destination:raise ValueError('destination required')
  answer=globals()[args.operation](args.source,args.destination)
 print(json.dumps(answer,ensure_ascii=False))
if __name__=='__main__':
 try:main()
 except Exception as error:
  print(json.dumps({'ok':False,'error_type':type(error).__name__,'details_redacted':True}));raise SystemExit(1)
