"""DiskMargin controller for local search and optional Windows idle checks."""
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone
import argparse, hashlib, json, math, os, subprocess, sys, tempfile, time, traceback

HERE = Path(__file__).resolve().parent
STATE = Path.home()/'.diskmargin/state'
CONF = STATE.parent/'projects.json'
INDEX = STATE/'lookup'
DATA = STATE/'state.json'
sys.path.insert(0, str(HERE))
import after_work, space_report, lookup, dashboard

QUIET = 3600
DEEP = 5400
MAX_RETRIES = 6
def stamp(ts=None):
    return datetime.fromtimestamp(ts if ts is not None else time.time(),timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

def emit(data):
    if sys.stdout:
        print(json.dumps(data, ensure_ascii=False,separators=(',',':')))

def store(path, raw):
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix='.tmp')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def read_state():
    if not DATA.exists(): return dict(enabled=False,projects={},history=[],alerts=[])
    result=json.loads(DATA.read_text('utf-8'))
    if result.get('v')!=1: raise ValueError('Invalid DiskMargin store')
    return result

@contextmanager
def lock(wait=60):
    import msvcrt
    with (STATE/'run.lock').open('a+b') as f:
        end=time.monotonic()+wait
        while True:
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
                break
            except OSError:
                if time.monotonic()>end: raise RuntimeError('Another review in progress')
                time.sleep(.35)
        try: yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)

def timer(action,due=None):
    exe=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    cmd=[str(exe),'-NoLogo','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(HERE/'timer.ps1'),'-Action',action]
    if action=='arm':
        cmd+=['-Due',stamp(math.ceil(max(due,time.time()+12))),'-Pythonw',str(Path(sys.executable).with_name('pythonw.exe'))]
    result=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,stdin=subprocess.DEVNULL,
                         creationflags=0x08000000,timeout=35)
    payload=json.loads(result.stdout.decode('utf-8-sig').strip().splitlines()[-1])
    if result.returncode or not payload.get('ok') or (action=='arm' and not payload.get('armed')):
        raise RuntimeError('Windows timer: '+str(payload))
    return payload

def specs():
    raw=CONF.read_bytes()
    cfg=json.loads(raw.decode('utf-8-sig'))
    result={}
    for item in cfg['projects']:
        root=Path(item['root'])
        if not root.is_absolute() or not root.name or str(root).startswith('\\\\') or '..' in root.parts:
            raise ValueError('Invalid private project root')
        paths=[]
        for sub in item.get('scan',['.']):
            if Path(sub).anchor or '..' in Path(sub).parts:raise ValueError('Invalid scan scope')
            d=root/sub
            if d==STATE or d in STATE.parents or STATE in d.parents or any(x.lower() in ('xwechat_files','wechat files') for x in d.parts):
                raise ValueError('Invalid placement')
            paths.append(d)
        key=item['name']
        if key in result or not paths: raise ValueError('Non-unique name')
        result[key]=(root,paths)
    return result,hashlib.sha256(raw).hexdigest()

def signature(spec):
    root,paths=spec
    try:
        after_work._folder(root)
        if any((root/p).exists() for p in after_work.BUSY): return None
        sig=hashlib.sha256()
        for d in paths:
            raw=after_work._probe(d)
            if raw is None:return None
            sig.update(raw[0])
        return sig.hexdigest()
    except (OSError,ValueError):return None

def inspect_project(spec,deep):
    root,paths=spec
    reports=[]
    for d in paths:
        item=space_report.report(d,duplicates=deep,top=4)
        groups=item.get('duplicate_groups',[])
        reports.append(dict(folder=str(d.relative_to(root)),files=item['files'],size=item['logical_bytes'],
             skipped=sum(item['skipped'].values()),issues=len(item['issues']),largest=item['largest'],
             groups=len(groups),repeated=item.get('repeated_logical_bytes',0),top=groups[:15]))
    return reports

def inspect_lookup(refresh=False):
    try:return (lookup.refresh if refresh else lookup.status)(INDEX)
    except Exception as e:return {'ok':False,'reason':type(e).__name__}

def note(s,action,project='',**details):
    line=dict(at=stamp(),action=action,project=project,**details)
    with (STATE/'events.jsonl').open('a',encoding='utf-8') as f:
        f.write(json.dumps(line,ensure_ascii=False,separators=(',',':'))+'\n')
    s['history']=(s['history']+[line])[-48:]

def pending(s):
    return [p for p in s['projects'].values() if p.get('due') and s['enabled']]

def reset(p,digest,now,tries=0):
    # A wake during a render still restarts the quiet interval. Retain the
    # last reliable comparison point for a later automatic handoff.
    prior=p.get('sig') or p.get('last_sig')
    p.clear()
    p.update(sig=digest,base=now,phase='light',due=now+QUIET,tries=tries)
    if digest is None and prior:p['last_sig']=prior

def begin(s,config,keys):
    for k in keys:
        sig=signature(config[k])
        reset(s['projects'].setdefault(k,{}),sig,time.time())
    note(s,'开始等待',count=len(keys))

def touch_changed(s,config,path):
    """Only a confirmed change in the registered scope can start a new wait."""
    reason='outside_registered_roots'
    changed=0
    for name,(root,paths) in config.items():
        if path!=root and not any(path==d or d in path.parents for d in paths):
            continue
        p=s['projects'].get(name,{})
        previous=p.get('sig') or p.get('last_sig')
        if not previous:
            reason='no_baseline'
            continue
        digest=signature(config[name])
        if digest is None:
            reason='busy_or_unreadable'
            continue
        if digest==previous:
            if reason=='outside_registered_roots':reason='unchanged'
            continue
        reset(p,digest,time.time())
        changed+=1
    if not changed:return reason
    note(s,'开始等待',count=changed)

def wake(s,config):
    """Can also be exercised with temporary roots and fake time in tests."""
    phases=[]
    for name,p in s['projects'].items():
        if not p.get('due') or p['due']>time.time()+0.1: continue
        stage=p['phase']
        try:
            spec=config[name]
            sig=signature(spec)
            if sig is None or sig!=p.get('sig'):
                tries=p.get('tries',0)+1
                reset(p,sig,time.time(),tries)
                msg='检测到变动，重新计时' if sig else '忙碌或暂不可读，延后'
                if tries>=MAX_RETRIES:
                    p.update(due=None,phase='held')
                    msg='多次变动或不可读，暂停至下次交接'
                note(s,msg,name)
                continue
            deep=stage=='deep' or time.time()-p['base']>=DEEP
            result=inspect_project(spec,deep)
            sig2=signature(spec)
            if sig2!=sig:
                tries=p.get('tries',0)+1
                reset(p,sig2,time.time(),tries)
                if tries>=MAX_RETRIES:p.update(due=None,phase='held')
                note(s,'盘点期间有变动，丢弃结果',name)
                continue
            p.update(reports=result,checked=stamp(),phase='done' if deep else 'deep',
                     due=None if deep else p['base']+DEEP)
            phases.append(name)
            note(s,'逐字节核对' if deep else '只读盘点',name,
                 groups=sum(i['groups'] for i in result),issues=sum(i['issues'] for i in result))
        except Exception as e:
            p.update(phase='error',due=None,error=type(e).__name__)
            note(s,'检查失败，保留源文件',name,error=type(e).__name__)
    return phases

def watch_known(s,r):
    # Compare to the first successful check, even if a later catalogue drops a link.
    if not r.get("ok"):return
    with lookup._db(INDEX) as db:
        idx=lookup._read(db,"index")
    valid={(i["project"],i["path"]) for i in idx["items"] if i["kind"]!="missing"}
    if "known" not in s:
        s["known"]=[(i["project"],i["path"]) for i in idx["items"] if i["kind"] in ("current","history") and not i["dir"]]
        s["missing_at_start"]=[(i["project"],i["path"]) for i in r["missing_items"]]
        s["baseline_time"]=stamp()
    s["not_indexed"]=[p for p in s["known"] if tuple(p) not in valid]
    was={tuple(x) for x in s["missing_at_start"]}
    s["broken_since"]=[(i["project"],i["path"]) for i in r["missing_items"] if (i["project"],i["path"]) not in was]

def audit(s):
    r=inspect_lookup(True)
    try:
        watch_known(s,r)
    except Exception as e:
        r=dict(r,ok=False,reason=type(e).__name__)
        note(s,'读取检索基线失败',error=type(e).__name__)
    note(s,'复查检索',tested=r.get('tested'),passed=r.get('passed'),a=r.get('a_tokens'),b=r.get('b_tokens'),
         new_missing=r.get('new_missing'),regressions=r.get('regressions'),ok=r.get('ok'),not_indexed=len(s.get('not_indexed',[])))
    if not r.get('ok') or r.get('new_missing') or r.get('regressions') or r.get('passed')!=r.get('tested') or s.get("not_indexed") or s.get("broken_since"):
        s['alerts']=(s['alerts']+[s['history'][-1]])[-30:]
    return r

def snapshot(s,st):
    return dict(enabled=s.get('enabled',False),pending=len(pending(s)),next=st.get('next') if st.get('armed') else None,
                timer=st,projects=len(s['projects']),tracked=len(s.get('known',[])),not_indexed=len(s.get('not_indexed',[])),
                new_broken=len(s.get('broken_since',[])),phases={k:sum(p['phase']==k for p in s['projects'].values())
                for k in ['light','deep','done','held','error']},alerts=len(s.get('alerts',[])),report=str(STATE/'status.html'))

def paint(s,st,r):
    info=snapshot(s,st)
    store(STATE/'status.html',dashboard.html(s,info,r))
    info['metrics']={k:r.get(k) for k in ['ok','passed','tested','missing_entries','new_missing','a_tokens','b_tokens','query_text_size','feedback','automatic']}
    return info

def save(s):
    s.update(v=1)
    store(DATA,json.dumps(s,ensure_ascii=False,separators=(',',':')))

def run(args):
    op=args.op
    if op=='find':return lookup.find(INDEX,args.value)
    if op=='feedback':
        lookup.feedback(INDEX,args.value,args.a_tokens,args.b_tokens)
        op='status'
    with lock(160 if op=='wake' else 35):
        s=read_state()
        if op in ('open','status'):
            out=paint(s,timer('status'),inspect_lookup())
            if op=='open':os.startfile(str(STATE/'status.html'))
            return out
        if op=='stop':
            s.update(enabled=False)
            note(s,'已主动停用')
            save(s)
            return paint(s,timer('cancel'),inspect_lookup())
        if op!='start' and not s['enabled']:return dict(enabled=False,skipped='disabled')
        try:
            cfg,identity=specs()
        except (OSError,ValueError,KeyError,TypeError):
            if op=='touch':return dict(enabled=True,skipped='config_unavailable')
            raise
        if op!='start' and s.get('config')!=identity:
            if op=='touch':return dict(enabled=True,skipped='config_changed')
            note(s,'授权目录配置有变化，暂停至手动重启')
            s['enabled']=False
            save(s)
            return paint(s,timer('cancel'),inspect_lookup())
        r=None
        if op=='start':
            if s.get('config')!=identity:
                for field in ('known','missing_at_start','baseline_time','not_indexed','broken_since'):
                    s.pop(field,None)
            s.update(enabled=True,config=identity,projects={})
            r=audit(s)
            begin(s,cfg,list(cfg))
        elif op=='touch':
            path=Path(os.path.abspath(args.value))
            reason=touch_changed(s,cfg,path)
            if reason:return dict(enabled=True,skipped=reason)
        elif op=='wake':
            changed=wake(s,cfg)
            if changed:r=audit(s)
        elif op=='audit':
            r=audit(s)
        due=[p['due'] for p in pending(s)]
        save(s)
        try:
            # Set one timer to the next phase. Projects with different quiet starts
            # within two minutes can be checked together, always after their deadline.
            first=min(due) if due else None
            st=timer('arm',max(t for t in due if t<=first+120)) if due else timer('cancel')
        except Exception as e:
            note(s,'Windows 唤起失败，需重启',error=str(e)[:230])
            save(s)
            paint(s,{},r or inspect_lookup())
            raise
        return paint(s,st,r or inspect_lookup())

def main():
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest='op',required=True)
    for name in ('start','stop','status','open','wake','audit'):sub.add_parser(name)
    for name in ('touch','find'):sub.add_parser(name).add_argument('value')
    feedback=sub.add_parser('feedback')
    feedback.add_argument('value',choices=('found','missing','fallback'))
    feedback.add_argument('--a-tokens',type=int)
    feedback.add_argument('--b-tokens',type=int)
    args=parser.parse_args()
    STATE.mkdir(exist_ok=True,parents=True)
    try:
        result=run(args)
        # Keep routine handoffs out of the model context, but surface exceptions.
        if args.op=='touch' and result.get('timer',{}).get('armed'):
            result={'armed':True}
        if args.op=='feedback':
            result={'recorded':True}
        emit(result)
        return 0
    except Exception as exc:
        with (STATE/'errors.log').open('a',encoding='utf-8') as log:
            log.write(stamp()+' '+args.op+'\n')
            traceback.print_exc(file=log)
        emit(dict(ok=False,error=str(exc)[:350]))
        return 1

if __name__=='__main__':
    sys.exit(main())
