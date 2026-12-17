"""On-demand local front end. Only the controller talks to Task Scheduler."""
import json
import os
import queue
import stat
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

APP = Path(__file__).resolve().parent
DATA = Path.home() / ".diskmargin" / "state"
REPORT = DATA / "status.html"
PYTHON = Path(sys.executable).with_name("python.exe")


def invoke(action, *args):
    worker = APP / "personal.py"
    result = subprocess.run(
        [str(PYTHON), "-B", "-S", "-X", "utf8", str(worker), action, *args],
        cwd=APP, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
        errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError("controller exit " + str(result.returncode))
    if action == "open":
        return {}
    obj = json.loads(result.stdout.strip().splitlines()[-1])
    if not isinstance(obj, dict) or obj.get("ok") is False:
        raise ValueError("Invalid response")
    return obj


def saved_report():
    if REPORT.is_file():
        os.startfile(str(REPORT))
        return True
    return False


def local_time(value):
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%m 月 %d 日 %H:%M")
    except (ValueError, AttributeError):
        return ""


def local_file(raw):
    """Only navigate to an existing local parent. Never launch a search hit."""
    p = Path(raw)
    if not p.is_absolute() or len(p.drive) != 2 or ".." in p.parts:
        return None
    try:
        for item in [p, *p.parents]:
            info = item.lstat()
            if getattr(info, "st_file_attributes", 0) & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE):
                return None
        return p if p.is_file() else None
    except (OSError, ValueError):
        return None


BG, INK, SUB = "#F1F6F5", "#15312F", "#4E6864"
PAPER, TEAL, LIGHT = "#FFFFFF", "#006A5B", "#E3F2ED"
FONT = "Microsoft YaHei UI"


class Window:
    def __init__(self, root):
        self.root = root
        self.box = queue.Queue()
        self.busy = False
        root.title("留点空  ·  DiskMargin")
        root.configure(bg=BG)
        root.option_add("*Font", "{" + FONT + "} 10")
        self.wrap = tk.Frame(root, bg=BG, padx=20, pady=15)
        self.wrap.pack(fill="both", expand=True)
        head = tk.Frame(self.wrap, bg=BG)
        head.pack(fill="x")
        self.label(head, "留点空", 17, True).pack(side="left")
        self.label(head, "DISKMARGIN", 9, color=SUB).pack(side="left", padx=12, pady=(9, 0))
        self.button(head, "打开报告", lambda: self.run("open"), True).pack(side="right")
        card = tk.Frame(self.wrap, bg=PAPER, padx=16, pady=14)
        card.pack(fill="x", pady=(14, 10))
        self.state = self.label(card, "正在读取状态…", 12, True)
        self.state.pack(anchor="w")
        self.detail = self.label(card, "项目静置 60 分钟盘点，90 分钟查重。", 9, color=SUB)
        self.detail.pack(anchor="w", pady=(3, 10))
        controls = tk.Frame(card, bg=PAPER)
        controls.pack(fill="x")
        self.start = self.button(controls, "重新计时", lambda: self.run("start"))
        self.start.pack(side="left")
        self.stop = self.button(controls, "停用", lambda: self.run("stop"))
        self.stop.pack(side="left", padx=7)
        self.button(controls, "刷新状态", lambda: self.run("status")).pack(side="right")
        self.start.configure(state="disabled")
        self.stop.configure(state="disabled")
        search = tk.Frame(self.wrap, bg=PAPER, padx=16, pady=14)
        search.pack(fill="both", expand=True)
        self.label(search, "找回文件", 12, True).pack(anchor="w")
        self.label(search, "用你记得的叫法试试，比如「展览海报」", 9, color=SUB).pack(anchor="w", pady=(3, 9))
        line = tk.Frame(search, bg=PAPER)
        line.pack(fill="x")
        self.button(line, "查找", self.search, True).pack(side="right", padx=(8, 0))
        self.query = tk.Entry(line, width=41, relief="flat", bg=BG, fg=INK, insertbackground=INK)
        self.query.pack(fill="both", expand=True, ipady=5)
        self.query.bind("<Return>", lambda event: self.search())
        self.results = tk.Frame(search, bg=PAPER)
        self.results.pack(fill="both", expand=True)
        self.message = self.label(self.wrap, "", 9, color=SUB)
        self.message.pack(anchor="w", pady=(10, 0))
        self.query.focus_set()
        root.bind("<Escape>", lambda event: root.destroy())
        self.run("status")

    @staticmethod
    def label(box, text, pt, bold=False, color=INK):
        return tk.Label(box, text=text, font=(FONT, pt, "bold" if bold else "normal"),
                        bg=box["bg"], fg=color, anchor="w", justify="left", padx=0)

    @staticmethod
    def button(box, text, callback, primary=False):
        return tk.Button(box, text=text, command=callback, padx=13, pady=5, relief="flat",
                         borderwidth=0, fg=PAPER if primary else TEAL, bg=TEAL if primary else LIGHT,
                         activeforeground=PAPER, activebackground="#005448", cursor="hand2")

    def note(self, text):
        self.message.configure(text=text)

    def run(self, action, *args):
        if self.busy:
            self.note("正在处理上一项，请稍候。")
            return
        self.busy = True
        self.note({"status": "正在读取本机状态…", "start": "正在盘点并重新计时，可能需要一分钟…",
                   "stop": "正在停用后续检查…", "find": "正在核对文件位置…",
                   "feedback": "正在记录结果…", "open": "正在刷新报告…" }[action])

        def worker():
            try:
                obj = invoke(action, *args)
            except (OSError, ValueError, RuntimeError, IndexError):
                obj = None
            self.box.put((action, obj))

        threading.Thread(target=worker, daemon=False).start()
        self.root.after(90, self.finish)

    def finish(self):
        try:
            action, obj = self.box.get_nowait()
        except queue.Empty:
            self.root.after(90, self.finish)
            return
        self.busy = False
        if obj is None:
            if action == "open":
                try:
                    if saved_report():
                        self.note("刷新失败，已打开上次的报告。")
                        return
                except OSError:
                    pass
            self.note("操作未确认，请刷新状态或查看报告。")
            return
        if action == "find":
            self.hits(obj)
        elif action == "feedback":
            for control in self.answers.winfo_children():
                control.configure(state="disabled")
            self.note("已记录这次反馈。谢谢！")
        elif action == "open":
            self.note("已请求用浏览器打开本机报告。")
        else:
            enabled = bool(obj.get("enabled"))
            pending = obj.get("pending", 0)
            when = local_time(obj.get("next"))
            title = "已停用自动盘点" if not enabled else ("待检查 " + str(pending) + " 个项目" if pending else "已开启，暂无待检查项目")
            info = "静置 60 分钟盘点，90 分钟查重。"
            if not enabled:
                info = "仍可找回文件和查看已有报告。"
            elif when:
                info = "下次检查  " + when + "  ·  本机时间"
            elif pending:
                info = "未读到下一次检查时间，请打开报告确认。"
            self.state.configure(text=title)
            self.detail.configure(text=info)
            self.start.configure(text="重新计时" if enabled else "开启盘点", state="normal")
            self.stop.configure(state="normal" if enabled else "disabled")
            self.note("只读盘点 · 关闭窗口不会停用定时检查" if enabled else "定时检查已停用。")

    def search(self):
        q = self.query.get().strip()
        if not q or q.startswith("-") or len(q) > 256:
            self.note("请输入一句简短的文件名或关键词。")
            return
        if not self.busy:
            for child in self.results.winfo_children():
                child.destroy()
        self.run("find", q)

    def hits(self, obj):
        count = 0
        for row in obj.get("matches", [])[:2]:
            path = local_file(row.get("absolute", ""))
            if path is None:
                continue
            result = tk.Frame(self.results, bg=PAPER)
            result.pack(fill="x", pady=(12, 0))
            label = self.label(result, row.get("label") or path.name, 10, True)
            label.configure(wraplength=max(self.results.winfo_width()-6, 310))
            label.pack(anchor="w")
            self.label(result, str(row.get("project", ""))[:28], 9, color=SUB).pack(anchor="w")
            field = tk.Entry(result, width=32, font=(FONT, 9), fg=SUB, readonlybackground=BG, relief="flat")
            field.insert(0, str(path))
            field.configure(state="readonly")
            field.xview_moveto(1.0)
            field.pack(fill="x", ipady=3, pady=5)
            self.button(result, "所在文件夹", lambda p=path: self.locate(p)).pack(side="left")
            self.button(result, "复制路径", lambda p=path: self.copy(p)).pack(side="left", padx=7)
            count += 1
        if not count:
            self.label(self.results, "没有核实到文件，可换一个关键词或去原目录找。", 9, color=SUB).pack(anchor="w", pady=(10, 0))
        self.answers = tk.Frame(self.results, bg=PAPER)
        self.answers.pack(fill="x", pady=(14, 0))
        for text, flag in (("找到了", "found"), ("另找才找到", "fallback"), ("没找到", "missing")):
            self.button(self.answers, text, lambda x=flag: self.run("feedback", x)).pack(side="left", padx=(0, 6))
        self.note("已回退到原目录检索。反馈仅记录结果类别。" if obj.get("status") == "fallback"
                  else "仅定位目录，不运行文件。反馈仅记录结果类别。")

    def locate(self, path):
        try:
            if local_file(path):
                os.startfile(str(path.parent), "explore")
                return
        except OSError:
            pass
        self.note("无法打开目录，文件可能已移动。请重新查找。")

    def copy(self, path):
        self.root.clipboard_clear()
        self.root.clipboard_append(str(path))
        self.note("已复制完整路径。")


if __name__ == "__main__":
    try:
        import tkinter as tk
        win = tk.Tk()
    except Exception:
        if not saved_report():
            invoke("open")
    else:
        Window(win)
        win.mainloop()
