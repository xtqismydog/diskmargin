"""Private, standalone local report. Escape all path and label text. No network assets."""
from html import escape
from datetime import datetime, timezone, timedelta
from pathlib import Path

def when(v):
    if not v:return '—'
    if isinstance(v,(int,float)):t=datetime.fromtimestamp(v,timezone.utc)
    else:t=datetime.fromisoformat(v.replace('Z','+00:00'))
    return t.astimezone().strftime('%m/%d %H:%M')

def size(v):
    for u in ('B','KiB','MiB','GiB','TiB'):
        if v<1024:return ('%d' % v if u=='B' else '%.2f' % v)+' '+u
        v/=1024
    return '—'

def html(s,info,r):
    e=lambda v:escape(str(v)) if v is not None else '—'
    at=when(datetime.now(timezone.utc).timestamp())
    result=['''<!doctype html><html lang="zh-CN"><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
<title>留点空 · 个人盘点</title><style>
*{box-sizing:border-box}body{background:#f3f6f4;margin:0;color:#203833;font:15px/1.75 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}main{max-width:900px;margin:auto;padding:24px 15px}header,footer{color:#546b66;font-size:13px}header{display:flex;justify-content:space-between;flex-wrap:wrap}section{margin:17px auto;background:white;border:1px solid #dce7e2;padding:20px 24px;border-radius:17px}h1,h2{margin:0 0 8px;line-height:1.36;font-weight:650}h1{font-size:25px}h2{font-size:19px}p{margin:8px 0;color:#435c55}strong,summary{color:#036b56}summary{cursor:pointer;font-weight:600}details{padding:9px 0}details+details{border-top:1px solid #e3ece9}table{font-size:14px;width:100%;border-collapse:collapse}td,th{text-align:left;vertical-align:top;padding:7px;border-bottom:1px solid #edf1ef;overflow-wrap:anywhere}th{color:#526c64;font-weight:500}small{font-size:13px;color:#506861}li{overflow-wrap:anywhere}ul{margin:4px 0;padding-left:20px}.warn{color:#95490e}.intro{padding:22px 24px;background:#113b34;color:#effdf9}.intro p{color:#d2ece3}.intro strong{color:#b5f1d2}a{color:#006d5b}@media(max-width:580px){section,.intro{padding:15px}h1{font-size:21px}td,th{padding:4px;font-size:13px}}
</style><main><header><b>留点空　DiskMargin / 本机个人版</b>''']
    put=result.append
    put(f'<span>{at} 本机时间 · 只读 · 不上传</span></header>')
    n=info['pending']
    action=('检查已停用' if not info['enabled'] else ('本轮检查结束' if not n else
        (f'下次检查　{when(info["next"])}' if info['next'] else '计时器未就绪，请在个人版重新启动')))
    put(f'<section class="intro"><h1>{action}</h1>')
    put(f'<p>已登记 {info["projects"]} 个项目，{n} 个还在等候。目录静默 60 分钟后盘点，90 分钟后核对相同内容。发现变动就重新计时。</p>')
    put('<p>本轮操作只生成本地报告和检索索引。<strong>工作文件未移动、未改名、未删除。</strong></p></section>')
    put('<section><h2>回头还能找到文件吗？</h2>')
    if not r.get('ok'):put('<p class="warn">本次索引或检索检查未通过。保留上次可用索引，优先回原项目核对。下列数值可能来自上一次成功检查。</p>')
    auto=r.get('automatic',{});fb=r.get('feedback',{})
    put(f'<p>检索库共 {e(r.get("files"))} 条记录。固定问题首条命中 <strong>{e(r.get("passed"))} / {e(r.get("tested"))}</strong>。从 {when(s.get("baseline_time"))} 开始核对 {info["tracked"]} 个当前及历史路径。</p>')
    put(f'<p>本轮比基线少收录 <strong>{info["not_indexed"]}</strong> 条，新增失效入口 <strong>{info["new_broken"]}</strong> 条。文件改名、主动换版、外接盘断开也可能引起变化，需要核实原因。</p>')
    lost=s.get('not_indexed',[])+s.get('broken_since',[])
    if lost:put('<details open><summary class="warn">和首次检查相比需要复核</summary><ul>'+''.join('<li>'+e(k)+' / '+e(v)+'</li>' for k,v in sorted(set(map(tuple,lost))))+'</ul></details>')
    put(f'<p>日常短索引命中 {auto.get("hit",0)} 次，实时回查 {auto.get("fallback",0)} 次，最终无结果 {auto.get("miss",0)} 次。人工核验找到 {fb.get("found",0)} 次，需另找 {fb.get("fallback",0)} 次，未找到 {fb.get("missing",0)} 次。这里只统计通过个人版查询或记录的事件。</p>')
    put(f'<details><summary>启用前已有 {len(s.get("missing_at_start",[]))} 条失效入口</summary><ul>')
    for k,v in s.get('missing_at_start',[]):put('<li>'+e(k)+' / '+e(v)+'</li>')
    put('</ul></details></section><section><h2>检索时给 AI 读了多少？</h2>')
    sizes=r.get("query_text_size",{})
    if sizes.get('pairs'):
        put(f'<p>实际查找中有 {sizes["pairs"]} 次能按同一份目录比较。若把结果交给 AI，原格式共 {sizes["a_tokens"]} Token，本次返回共 {sizes["b_tokens"]} Token。这里也包括在桌面窗口发起的查找。</p>')
    else:put('<p>日常查找还没有可比较的样本。下面是固定题的结果。</p>')
    a,b=r.get('a_tokens'),r.get('b_tokens')
    if a and b:
        put(f'<p>通过检查的固定题中，原命令最多返回 5 项，合计 <strong>{a}</strong> 个输入 Token。精简结果最多返回 2 项，合计 <strong>{b}</strong> 个，变化 {(b-a)/a:+.1%}。</p>')
    put('<small>仅统计返回文本，按 o200k_base 编码。没有模型调用，也未计入后续补读、提示词与缓存。固定题使用同一份目录和排序，结果缩短不能证明整轮成本下降。</small>')
    if fb.get('pairs'):
        put(f'<p>同口径整轮配对 {fb["pairs"]} 次，原流程 {fb["a_tokens"]}，精简流程 {fb["b_tokens"]}。</p>')
    else:put('<p>整轮对话还没有配对实测数据。</p>')
    put('<details><summary>打开固定找回题和各题用量</summary><table><tr><th>问题</th><th>首条</th><th>原命令</th><th>精简</th></tr>')
    for row in r.get('cases',[]):
        put('<tr><td>'+e(row['query'])+'</td><td>'+('正确' if row['passed'] else '待查')+'</td><td>'+e(row.get('a_tokens'))+'</td><td>'+e(row.get('b_tokens'))+'</td></tr>')
    put('</table></details></section><section><h2>这次检查了哪些项目？</h2>')
    put('<small>每个已登记范围内独立比对。只读检查不腾出空间。相同内容可能承担不同用途，硬链接不重复计入。未做跨项目删除建议。</small>')
    phases={'light':'等待盘点','deep':'已盘点，等待查重','done':'已查重','held':'暂缓','error':'未完成'}
    for title,p in s['projects'].items():
        stage=phases[p['phase']] if info['enabled'] else '已停用'
        report=p.get('reports',[])
        qty=(' · '+str(sum(v['groups'] for v in report))+' 组重复') if stage=='已查重' else ''
        at2=when(p.get('due') or p.get('checked')) if info['enabled'] else '—'
        put(f'<details><summary>{e(title)} · {stage}{qty} · {at2}</summary>')
        if not report:put('<p>本轮还没有可用的盘点结果。</p>')
        for v in report:
            put(f'<p>{e(v["folder"])}　{v["files"]} 个实体，逻辑大小 {size(v["size"])}，跳过 {v["skipped"]}，异常 {v["issues"]}。</p>')
            if v['groups']:put(f'<p>额外相同副本合计 {size(v["repeated"])}。按重复量展示前 15 组。</p>')
            put('<ul>')
            for row in v['top']:put(f'<li>{size(row["bytes_each"])} × {len(row["paths"])}　'+e(' ｜ '.join(row['paths'][:5]))+'</li>')
            put('</ul><small>较大的文件</small><ul>')
            for item in v['largest']:put(f'<li>{size(item["logical_bytes"])}　{e(item["path"])}</li>')
            put('</ul>')
        put('</details>')
    put('</section><section><details><summary>最近的检查记录</summary><ul>')
    for row in reversed(s['history']):
        put('<li>'+when(row['at'])+'　'+e(row['action'])+' '+e(row.get('project',''))+(' · '+str(row.get('passed'))+'/'+str(row.get('tested')) if 'tested' in row else '')+'</li>')
    put('</ul></details></section><footer>本页只在本机生成。后台更新后按 F5 刷新。记录不含查询原文和对话内容。</footer></main></html>')
    return ''.join(result)
