# 留点空 · DiskMargin

只记得要找“上次改过的展览海报”，还记得它最后叫哪个文件吗？

留点空是给人和 Agent 共用的本地工具。它读项目说明中的链接，帮你找回当前稿和旧稿。你离开后，它还可以盘点中间产物，找出内容相同的副本，留给你判断哪些仍有用。**不会自动移动或删除工作文件。**

## 先跑一个不碰个人文件的例子

在仓库目录用 Windows PowerShell 执行，使用 Python 3.9 或更高版本。演示只用标准库，不用安装模型或配置密钥。

~~~powershell
python -B -S -X utf8 demo.py
~~~

示例在临时目录里创建一份展览海报和一个副本。你会看到三件事：

1. 用中文标题“展览海报”找到 README 链接指向的 `poster.md`。
2. 模拟改坏检索规则，首条结果没通过检查，保留上一次通过检查的索引。
3. 用 SHA-256 和逐字节比较核对副本。两个文件仍然都在。示例退出时清理自己的临时目录。

## 只想看一个目录有多少副本？

~~~powershell
python -B -S -X utf8 space_report.py --root "D:\Work\Exhibit" --duplicates
~~~

换成自己的本地项目路径。去掉 `--duplicates` 就只做基础盘点。程序先按大小筛选，内容相同的独立副本才计入重复量，硬链接不重复算。独立发布包和渲染目录里的成片可能完全相同，但用途不同，**报告的重复字节数不等于可释放空间**。

## 按项目查找

在用户主目录创建 `.diskmargin/projects.json`，最小配置如下。将 root 换成存在的绝对路径。只选自己信任的小型工作目录，避开整个盘符、应用数据目录和实时同步目录。

~~~json
{
  "projects": [
    {"name": "展览", "root": "D:/Work/Exhibit"}
  ]
}
~~~

在项目 README.md 里写一个相对链接，例如 `[展览海报](poster.md)`。首次建立索引，然后检索。也可以用带 Tk 的 Python 打开桌面窗口。

~~~powershell
python -B -S -X utf8 lookup.py refresh
python -B -S -X utf8 personal.py find "展览海报"
python -B -S -X utf8 launcher.pyw
~~~

检索优先使用本地索引，返回最多两条候选。文件发生变化时会尝试实时查找。默认读取 README.md、PROJECT_CARD.md 和 review/current/ACCEPTANCE_NOTE.md 中的本地链接，识别“历史版本”等小节。重要查询可以在对应项目对象中加上可选字段：

~~~json
"checks": [{"query": "展览海报", "path": "poster.md", "kind": "current"}]
~~~

刷新时会检查首条结果。旧稿使用 `history`。先用自己的样例确认查询和相对路径。如主动移除既有测试，旧索引的回归保护可能阻止刷新，请先核对本地记录。

## 让 Agent 在写完后通知工具

Windows 上可选。开启后会为当前登录用户登记一个一次性计划任务。需要 Windows PowerShell、任务计划程序和与 Python 同目录的 pythonw.exe。运行前请确认仓库和解释器会保留在当前位置。

~~~powershell
python -B -S -X utf8 personal.py start
python -B -S -X utf8 personal.py touch "D:\Work\Exhibit"
python -B -S -X utf8 personal.py status
python -B -S -X utf8 personal.py open
python -B -S -X utf8 personal.py stop
~~~

- `start` 为所有登记项目建立基线。可以在自己的 Agent 说明中加入一句“仅在确实写入并验证项目成果后，对对应项目执行一次 touch”。只讨论、只读文件时跳过。工具还会检查目录元数据是否变化。
- 静置 60 分钟后轻量盘点，90 分钟后查重。到点发现写入会延后。判断依据是文件变化和忙碌标记，工具无法判断人是否在电脑前，也不会读取聊天记录。关机或未登录可能延迟检查。
- `open` 打开本地报告。关闭窗口不会停用检查。移动仓库或卸载前先用 `stop` 取消任务。关闭盘点后仍可查找文件。
- 索引、日志和本地报告保存在 `~/.diskmargin/state/`，可能含路径、项目名和固定测试题，请勿公开。程序不调用 LLM。仅当本地已有可用的 tiktoken 和经校验的 o200k_base 缓存时，才附加返回文本的 Token 统计。

## 验证与相关项目

~~~powershell
python -B -S -X utf8 -m unittest discover -v
~~~

单元测试使用临时文件和模拟计时器。可选的 `test_timer.ps1` 会在 Windows 注册再撤销一项独立的一次性测试任务，不属于默认测试。

[Human-AI Workspace](https://github.com/xtqismydog/human-ai-workspace) 记录当前成果、人工修改和待确认的决定。留点空复用了其中的文件检索和盘点代码，并提供独立配置、短结果、回归检查和空闲调度。两个仓库可以分别使用。
