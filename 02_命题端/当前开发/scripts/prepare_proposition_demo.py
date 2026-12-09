"""Create reproducible V11 candidates/gaps/supplement/merge in an isolated directory.

python scripts/prepare_proposition_demo.py --levels 1-7
Uses existing reviewed sentences as workflow demonstration, not new authored questions.
Does not change final.json, formal review decisions, or the running database.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from lib import load_level, validate_bank
from stats import compute


def check(items, level):
    _, results, duplicates, texts = validate_bank(items,level)
    invalid = sum(not result['ok'] for result in results)
    stats, plan = compute(level,items)
    return {'questions':len(items),'invalid':invalid,'duplicate_ids':duplicates,
            'duplicate_texts':texts,'stats':stats,'adjust_plan':plan}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--levels',default='1',help='1 或 1-7')
    parser.add_argument('--output',type=Path,default=ROOT/'reports/proposition_demo_20261208')
    args=parser.parse_args()
    try:
        if '-' in args.levels:
            start,end=args.levels.split('-',1)
            levels=list(range(int(start),int(end)+1))
        else:
            levels=[int(args.levels)]
    except ValueError:
        parser.error('等级写法应为1或1-7')
    if not levels or any(x not in range(1,8) for x in levels):parser.error('等级范围必须为1—7')
    output=args.output.resolve()
    if output.exists() and any(output.iterdir()):
        parser.error('输出目录非空，请指定新的隔离目录；不覆盖已有演示证据')
    output.mkdir(parents=True,exist_ok=True)
    summary=[]
    for n in levels:
        bank=ROOT/f'banks/level{n}/final.json';before=bank.read_bytes()
        rows=json.loads(before)['items'];candidate=rows[:max(1,len(rows)//4)];supplement=rows[len(candidate):]
        folder=output/f'level{n}';folder.mkdir()
        cfg=load_level(n);first=check(candidate,cfg);final=check(candidate+supplement,cfg)
        assert first['invalid']==0 and first['stats']['verdict']=='fail', '演示候选库未形成预期缺口'
        assert final['invalid']==0 and final['stats']['verdict']=='pass', '合并后的题库未达标'
        for name,data in [('01_候选题库.json',{'items':candidate}),('02_补题增量.json',{'items':supplement}),
                          ('03_合并达标题库.json',{'items':candidate+supplement}),
                          ('01_校验统计与补题计划.json',first),('03_合并后校验统计.json',final)]:
            (folder/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
        assert bank.read_bytes()==before
        result={'level':n,'candidate':len(candidate),'supplement':len(supplement),'final':len(rows),
                'candidate_invalid':first['invalid'],'candidate_stats':first['stats']['verdict'],
                'final_invalid':final['invalid'],'final_stats':final['stats']['verdict'],
                'formal_bank_sha256_unchanged':hashlib.sha256(before).hexdigest()}
        summary.append(result);print(json.dumps(result,ensure_ascii=False),flush=True)
    (output/'演示准备结果.json').write_text(json.dumps({'source':'已复核正式句的隔离演示副本，并非新增题量',
        'levels':summary},ensure_ascii=False,indent=2),encoding='utf-8')


if __name__=='__main__':main()
