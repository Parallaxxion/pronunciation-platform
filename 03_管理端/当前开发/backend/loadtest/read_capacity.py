"""Read-only admin/proposition latency against an isolated local demo."""
import argparse,asyncio,json,time
from pathlib import Path
from urllib.parse import urlsplit
import httpx
from common import percentiles,write_json

async def run(a):
    u=urlsplit(a.base)
    if u.scheme!='http' or u.hostname!='127.0.0.1' or not u.port or u.port<8950 or u.path or u.query or u.username or not (a.root/'DEMO_ONLY').is_file():raise ValueError('Isolated loopback demo required')
    token=(a.root/'access-token.txt').read_text().strip()
    paths=['/api/v1/admin/statistics','/api/v1/admin/recordings?limit=20','/gateway/proposition/api/statistics','/gateway/proposition/api/questions?level=1&status=published']
    result={'scope':'read_only_existing_synthetic_load_dataset','tiers':[]}
    async with httpx.AsyncClient(base_url=a.base,headers={'Authorization':'Bearer '+token},trust_env=False,timeout=30) as c:
        c0=await c.get('/api/portal/config');assert c0.json()['mode']=='isolated_demo'
        for tier in [1,5,10,20]:
            rows=[]
            for path in paths:
                async def one():
                    t=time.monotonic();r=await c.get(path);return time.monotonic()-t,r.status_code
                values=await asyncio.gather(*(one() for _ in range(tier)))
                rows.append({'path':path,'latency':percentiles([v[0] for v in values]),'errors':sum(v[1]!=200 for v in values)})
            result['tiers'].append({'concurrent_requests':tier,'routes':rows})
        t=time.monotonic();r=await c.get('/api/v1/admin/export');r.raise_for_status()
        result['export']={'seconds':round(time.monotonic()-t,3),'bytes':len(r.content),'http_status':r.status_code}
    write_json(a.output,result);print(json.dumps(result,ensure_ascii=False))
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base',required=True);p.add_argument('--root',required=True,type=Path);p.add_argument('--output',required=True,type=Path);asyncio.run(run(p.parse_args()))
