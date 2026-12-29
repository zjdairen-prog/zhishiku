"""Windows desktop wizard. Keep the UI process separate from Docker and its credentials."""

from __future__ import annotations

import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urlsplit

import release_library as library

BASE = (
    Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
)
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
FONT = "Microsoft YaHei UI"
INK = "#143044"
TEAL = "#006c65"
MUTED = "#466074"
BG = "#f0f4f7"
WHITE = "#ffffff"
PUBLIC_BASE = "public-base-v1"
OFFICIAL = "official-v1"


def read(path):
    return json.loads(path.read_bytes())


def supports_official(info):
    return (
        info.get("distribution") == PUBLIC_BASE and info.get("acquisition") == OFFICIAL
    )


def failed_keys(rows, stats):
    """Only retry eligible entries in the current instance's coverage snapshot."""
    ids = stats.get("failed_ids")
    if not isinstance(ids, list):
        return []
    failed = {str(i) for i in ids if type(i) is int}
    fingerprints = stats.get("failed_fingerprints")
    return [
        key
        for key, row in rows.items()
        if key in failed
        and row["mode"] == "online"
        and (fingerprints is None or fingerprints.get(key) == row["sha256"])
    ]


def confirm_acquisition(win, candidates, limit, retry=False):
    """Consent is scoped to this operation and is never stored or preselected."""
    dialog = tk.Toplevel(win)
    dialog.withdraw()
    dialog.transient(win)
    dialog.title("重试失败项" if retry else "核对本次官网下载范围")
    archive = any(
        urlsplit(row["url"]).path.lower().endswith(".zip") for _, row in candidates
    )
    dialog.geometry("790x550" if archive else "790x490")
    dialog.minsize(660, 420)
    body = ttk.Frame(dialog, padding=16)
    body.pack(fill="both", expand=True)
    count = len(candidates)
    quota = count if limit == "全部" else min(count, int(limit))
    scope = "上次获取失败的官网条目" if retry else "选定范围内的官网条目"
    ttk.Label(
        body,
        text=f"{scope}共 {count} 项，本次最多尝试 {quota} 项。",
        font=(FONT, 12, "bold"),
    ).pack(anchor="w")
    ttk.Label(
        body,
        text="请核对下列每个站点及文件的授权。只获准处理部分文件时，请取消后在目录中仅选获准条目。软件不授予使用权，商业报告和再分发须另核。"
        + (
            "\n所选含官网 ZIP，可能接收完整压缩包。仅在有权接收整包时勾选。程序只导入确认范围内指纹匹配的 PDF。"
            if archive
            else ""
        ),
        wraplength=610,
        foreground=MUTED,
    ).pack(anchor="w", pady=6)
    foot = ttk.Frame(body)
    foot.pack(side="bottom", fill="x")
    confirmed = tk.BooleanVar(master=dialog, value=False)
    accepted = False

    def accept():
        nonlocal accepted
        if confirmed.get():
            accepted = True
            dialog.destroy()

    ttk.Checkbutton(
        foot,
        text="我已核实有权从所列官网自动下载、本地保存并建立检索索引，\n且仅在许可范围内使用这些文件。"
        + ("我也有权接收完整压缩包。" if archive else ""),
        variable=confirmed,
    ).pack(anchor="w", pady=10)
    proceed = ttk.Button(
        foot, text="确认并继续", style="Go.TButton", command=accept, state="disabled"
    )
    proceed.pack(side="right")
    confirmed.trace_add(
        "write",
        lambda *_: proceed.configure(state="normal" if confirmed.get() else "disabled"),
    )
    cancel = ttk.Button(foot, text="取消", command=dialog.destroy)
    cancel.pack(side="right", padx=8)
    scroll = ttk.Scrollbar(body)
    scroll.pack(side="right", fill="y")
    listing = tk.Text(
        body,
        wrap="word",
        relief="flat",
        padx=9,
        pady=6,
        bg=BG,
        fg=INK,
        yscrollcommand=scroll.set,
    )
    listing.pack(fill="both", expand=True)
    scroll.configure(command=listing.yview)
    for key, row in candidates:
        source = urlsplit(row["url"])
        host = source.hostname
        alternate = (row.get("permission") or {}).get("alternate")
        if alternate:
            host += " 和 " + urlsplit(alternate["url"]).hostname + "（备用）"
        if source.path.lower().endswith(".zip"):
            host = f"{host}（整包 ZIP）"
        listing.insert(
            "end", f"#{key}    {row['title']}    {host}\n{row['rights']}\n\n"
        )
    listing.configure(state="disabled")
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    dialog.deiconify()
    dialog.grab_set()
    cancel.focus_set()
    win.wait_window(dialog)
    return accepted


def preflight(bundle, home, port, new):
    exe = bundle / "OHKB.exe"
    info = read(bundle / "release.json")
    data = library.catalog(bundle, info)
    library.check(
        exe.is_file() and (not info.get("cli") or library.sha(exe) == info["cli"]),
        "命令行程序缺失或损坏",
    )
    if new:
        library.check(
            home != bundle
            and bundle not in home.parents
            and home not in bundle.parents,
            "实例目录请与安装包分开",
        )
        library.check(not (home / "instances").exists(), "已有实例，禁止重复安装")
        library.check(1024 <= port <= 65535, "端口范围为 1024 至 65535")
        with socket.socket() as s:
            s.bind(("127.0.0.1", port))
    library.check(shutil.which("docker"), "请先安装并启动 Docker Desktop")
    host = next(p for p in [home, *home.parents] if p.exists())
    free = shutil.disk_usage(host).free / 1024**3
    result = subprocess.run(
        ["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"],
        capture_output=True,
        creationflags=HIDDEN,
        timeout=25,
    )
    library.check(
        result.stdout.strip() == b"linux/amd64",
        "请启动 Docker Desktop 的 Linux x64 引擎",
    )
    comp = subprocess.run(
        ["docker", "compose", "version"],
        capture_output=True,
        creationflags=HIDDEN,
        timeout=20,
    )
    library.check(comp.returncode == 0, "缺少 Docker Compose")
    if new and info.get("distribution") == PUBLIC_BASE:
        library.check(
            (bundle / "model.zip").is_file()
            and (bundle / "runtime/deploy/release/Dockerfile").is_file(),
            "请完整解压安装包，保留 runtime 目录，并将 model.zip 放在 Setup.exe 旁。",
        )
    elif new:
        library.check(
            (bundle / "model.zip").is_file()
            and all(
                (bundle / p["name"]).stat().st_size == p["size"] for p in info["parts"]
            ),
            "请先补齐模型和镜像分卷",
        )
    for r in data["documents"]:
        if r["mode"] == "bundle":
            library.public_path(bundle, r)
    return (
        f"已连接 Linux x64 引擎，实例盘剩余 {free:.1f} GB。请另行检查 Docker 磁盘空间。"
    )


def launch(bundle, argv, password, events):
    process = subprocess.Popen(
        [str(bundle / "OHKB.exe"), *argv],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf8",
        errors="replace",
        creationflags=HIDDEN,
        cwd=bundle,
    )
    with process:
        if password:
            process.stdin.write(password + "\n")
        process.stdin.close()
        for line in process.stdout:
            line = line.strip()
            if not line or line.startswith(
                (
                    "Container ",
                    "INFO  [alembic",
                    "/opt/oh",
                    "return Qdrant",
                )
            ):
                continue
            if any(
                k in line.lower()
                for k in (
                    "password",
                    "redis://",
                    "postgresql",
                    "secret",
                    "api_key",
                    "bearer ",
                )
            ):
                continue
            events.put(("line", line))
    library.check(
        process.returncode == 0,
        "操作未完成，请看运行记录。原实例指针未被本次失败替换。",
    )


class Wizard:
    def __init__(self, win, bundle):
        self.win, self.bundle = win, bundle
        info = read(bundle / "release.json")
        self.public = info.get("distribution") == PUBLIC_BASE
        self.acquisition = supports_official(info)
        self.data = library.catalog(bundle, info)
        self.catalog_digest = info["catalog"]
        self.rows = {str(r["id"]): r for r in self.data["documents"]}
        self.queue = queue.Queue()
        self.busy = False
        self.actions = []
        self.stats = {}
        self.home = tk.StringVar(
            value=str(Path(os.getenv("LOCALAPPDATA", Path.home())) / "OHKB")
        )
        self.port = tk.StringVar(value="18080")
        self.pwd = tk.StringVar()
        self.confirm = tk.StringVar()
        self.folder = tk.StringVar()
        self.reviews = tk.StringVar()
        self.permission = tk.StringVar()
        self.online = tk.BooleanVar(value=False)
        self.only_selected = tk.BooleanVar(value=False)
        self.only_failed = tk.BooleanVar(value=False)
        self.filter = tk.StringVar()
        self.scope = tk.StringVar(value="全部来源")
        self.missing = tk.BooleanVar()
        self.coverage = tk.StringVar()
        self.status = tk.StringVar(value="就绪    ·    请先选择本机数据目录")
        self.detail = tk.StringVar(
            value="选中条目查看核验依据和官网入口。按住 Ctrl 或 Shift 可多选。"
        )
        self.batch = tk.StringVar(value="10")

        win.title(
            "职业健康知识库   ·   公开基础版"
            if self.public
            else "职业健康知识库   ·   安装与更新"
        )
        win.geometry("990x734")
        win.minsize(920, 700)
        win.configure(bg=BG)
        win.option_add("*Font", (FONT, 10))
        # On scaled desktops keep the action row in view, even at the minimum
        # supported window size. Preserve the user's preferred font scaling.
        self.compact = float(win.tk.call("tk", "scaling")) > 1.4
        st = ttk.Style(win)
        st.theme_use("clam")
        st.configure(".", font=(FONT, 10), foreground=INK, background=WHITE)
        st.configure(
            "TButton",
            padding=(13, 3 if self.compact else 7),
            width=0,
            background="#e6eff3",
            borderwidth=0,
        )
        st.map("TButton", background=[("active", "#dbe9ee")])
        st.configure(
            "Go.TButton", background=TEAL, foreground=WHITE, font=(FONT, 10, "bold")
        )
        st.map(
            "Go.TButton", background=[("disabled", "#9bafbb"), ("active", "#00574f")]
        )
        st.configure("TEntry", padding=3 if self.compact else 6, fieldbackground=WHITE)
        st.configure("TNotebook", background=BG, borderwidth=0)
        st.configure("TNotebook.Tab", padding=(20, 9), background=BG, foreground=MUTED)
        st.map(
            "TNotebook.Tab",
            background=[("selected", WHITE)],
            foreground=[("selected", TEAL)],
        )
        st.configure("Treeview", rowheight=27, fieldbackground=WHITE)
        st.configure(
            "Treeview.Heading", font=(FONT, 10, "bold"), padding=5, background="#edf4f7"
        )
        st.map(
            "Treeview",
            background=[("selected", TEAL)],
            foreground=[("selected", WHITE)],
        )
        head = tk.Frame(win, bg=INK, padx=26, pady=9 if self.compact else 16)
        head.pack(fill="x")
        tk.Label(
            head, text="职业健康知识库", font=(FONT, 18, "bold"), bg=INK, fg=WHITE
        ).pack(side="left")
        tk.Label(
            head, textvariable=self.coverage, bg=INK, fg="#bcf2e9", font=(FONT, 11)
        ).pack(side="right")
        self.tabs = ttk.Notebook(win)
        self.tabs.pack(fill="both", expand=True, padx=19, pady=(14, 0))
        self.setup, self.catalog, self.manage, self.output = [
            ttk.Frame(self.tabs, padding=(22, 14)) for i in range(4)
        ]
        for page, title in zip(
            (self.setup, self.catalog, self.manage, self.output),
            (
                "01    安装与启动",
                "02    标准与缺件",
                "03    升级与备份",
                "04    运行记录",
            ),
        ):
            self.tabs.add(page, text=title)
        self.progress = ttk.Progressbar(win, mode="indeterminate")
        self.progress.pack(fill="x", padx=19)
        tk.Label(win, textvariable=self.status, anchor="w", bg=BG, fg=MUTED).pack(
            fill="x", padx=22, pady=9
        )
        self.setup_page()
        self.catalog_page()
        self.maintenance()
        self.log = tk.Text(
            self.output,
            wrap="word",
            bg="#102d3e",
            fg="#e5f5f7",
            relief="flat",
            padx=14,
            pady=12,
            font=(FONT, 10),
            state="disabled",
        )
        self.log.pack(fill="both", expand=True)
        self.home.trace_add("write", lambda *_: self.refresh())
        self.refresh()
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.after(120, self.poll)

    def row(self, page):
        box = ttk.Frame(page)
        box.pack(fill="x", pady=2 if self.compact else 5)
        return box

    def text(self, page, message, strong=False):
        ttk.Label(
            page,
            text=message,
            font=(FONT, 13 if strong else 10, "bold" if strong else "normal"),
            foreground=INK if strong else MUTED,
            wraplength=805,
            justify="left",
        ).pack(anchor="w", pady=2 if self.compact else 5)

    def button(self, box, label, fn, primary=False):
        btn = ttk.Button(
            box, text=label, command=fn, style="Go.TButton" if primary else "TButton"
        )
        btn.pack(side="left", padx=(0, 9))
        self.actions.append(btn)
        return btn

    def field(self, page, label, value, browse=None, secret=False):
        line = self.row(page)
        ttk.Label(line, text=label, width=15).pack(side="left")
        ttk.Entry(line, textvariable=value, show="●" if secret else "").pack(
            side="left", fill="x", expand=True, padx=(0, 10)
        )
        if browse:

            def choose():
                chosen = (
                    filedialog.askopenfilename(filetypes=[(label, "*.json")])
                    if browse == "file"
                    else filedialog.askdirectory()
                )
                if chosen:
                    value.set(chosen)

            self.button(line, "选择", choose)

    def setup_page(self):
        p = self.setup
        self.text(p, "准备本机环境", True)
        self.text(
            p,
            "先启动 Docker Desktop，首次安装须联网。预留至少 25 GB，实例目录单独保存。"
            if self.acquisition
            else "先启动 Docker Desktop。首次安装需联网从官方获取软件依赖并在本机构建镜像，请预留至少 25 GB。实例目录请单独保存，升级时需另留备份空间。"
            if self.public
            else "先启动 Docker Desktop。首次部署建议预留 25 GB，实例目录请单独保存。升级时需额外预留备份和新副本空间。",
        )
        self.field(p, "实例目录", self.home, "dir")
        self.field(p, "首次安装端口", self.port)
        self.field(p, "管理员密码", self.pwd, secret=True)
        self.field(p, "再次输入", self.confirm, secret=True)
        self.text(
            p,
            "管理员密码至少 12 个字符。已有实例请直接启动，沿用原密码和端口。",
        )
        self.text(p, "标准库来源", True)
        n = sum(r["mode"] == "online" for r in self.rows.values())
        b = sum(r["mode"] == "bundle" for r in self.rows.values())
        self.text(
            p,
            f"随包 {b} 份规章，默认不下载标准。{n} 份可按授权从官网获取。授权范围有限时，请先在“标准与缺件”中多选，再在本页勾选“仅所选”。"
            if self.acquisition
            else f"基础版随包提供 {b} 份规章。标准和校订不自动下载。安装后可在下方选择有权使用的原件目录，在“升级与备份”中补入原件和私人校订。"
            if self.public
            else f"随包 {b} 份，另可从官网核对 {n} 份。GB 39800.1 不自动下载。仅允许机构按许可范围自备正版原件。",
        )
        self.field(p, "自备原件（可选）", self.folder, "dir")
        if self.acquisition or not self.public:
            line = self.row(p)
            ttk.Checkbutton(
                line,
                text="从官网获取缺件"
                if self.acquisition
                else "从官方获取缺件，仅供本人有权使用的范围",
                variable=self.online,
            ).pack(side="left")
            if self.acquisition:
                ttk.Checkbutton(line, text="仅所选", variable=self.only_selected).pack(
                    side="left", padx=8
                )
            ttk.Label(line, text="   每次最多").pack(side="left")
            ttk.Combobox(
                line,
                width=6,
                values=("5", "10", "30", "全部"),
                textvariable=self.batch,
                state="readonly",
            ).pack(side="left", padx=6)
            ttk.Label(
                line,
                text="份，下载前须确认授权"
                if self.acquisition
                else "份，按需分批建索引",
            ).pack(side="left")
        tools = self.row(p)
        self.button(tools, "检查环境", lambda: self.run("check"))
        self.install = self.button(tools, "开始安装", lambda: self.run("install"), True)
        self.start = self.button(tools, "启动并打开", lambda: self.run("start"))
        self.button(tools, "查看目录", lambda: self.tabs.select(self.catalog))

    def catalog_page(self):
        p = self.catalog
        bar = self.row(p)
        ttk.Label(bar, text="查找  ").pack(side="left")
        ttk.Entry(bar, textvariable=self.filter, width=17 if self.compact else 23).pack(
            side="left"
        )
        ttk.Combobox(
            bar,
            values=[
                "全部来源",
                *(
                    label
                    for mode, label in library.LABELS.items()
                    if self.acquisition or not self.public or mode != "online"
                ),
            ],
            width=11,
            state="readonly",
            textvariable=self.scope,
        ).pack(side="left", padx=10)
        ttk.Checkbutton(bar, text="只看缺件", variable=self.missing).pack(side="left")
        if self.acquisition:
            ttk.Checkbutton(bar, text="只看失败", variable=self.only_failed).pack(
                side="left", padx=6
            )
            self.button(bar, "核对完整度", lambda: self.run("verify"))
            bar = self.row(p)
        else:
            self.button(bar, "核对实例", lambda: self.run("verify"))
        self.button(bar, "补入所选", lambda: self.run("selected"), True)
        self.button(bar, "按安装页设置补件", lambda: self.run("sync"))
        if self.acquisition:
            self.button(bar, "重试失败项", lambda: self.run("retry"))
            ttk.Label(
                bar,
                text="仅重试上次官网失败项，沿用批量上限。",
                foreground=MUTED,
            ).pack(side="left")
        bottom = ttk.Frame(p)
        bottom.pack(side="bottom", fill="x")
        self.links = self.row(bottom)
        self.button(self.links, "查看官方依据", lambda: self.open_ref(False))
        self.button(
            self.links,
            "查看许可依据" if self.acquisition else "查看分发依据",
            lambda: self.open_ref(True),
        )
        ttk.Label(
            self.links,
            text="Ctrl 或 Shift 多选。联网需在安装页勾选，重试单独确认。"
            if self.acquisition
            else "请在安装页选择自备原件目录。仅目录条目只提供核查线索。"
            if self.public
            else "仅核对目录的项目不自动处理。下载方式和自备原件目录见安装页。",
            foreground=MUTED,
        ).pack(side="left")
        ttk.Label(
            bottom,
            textvariable=self.detail,
            justify="left",
            anchor="nw",
            wraplength=805,
            foreground=MUTED,
        ).pack(fill="x", pady=5)
        middle = ttk.Frame(p)
        middle.pack(fill="both", expand=True, pady=6)
        cols = ("id", "title", "source", "state")
        self.tree = ttk.Treeview(
            middle, columns=cols, show="headings", selectmode="extended"
        )
        for c, t, w in zip(
            cols,
            ("序号", "标准号或文件名", "可用渠道", "当前实例"),
            (55, 444, 108, 170),
        ):
            self.tree.column(c, width=w, minwidth=45, stretch=c == "title")
            self.tree.heading(c, text=t)
        scroll = ttk.Scrollbar(middle, command=self.tree.yview)
        self.tree.config(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.describe)
        self.tree.tag_configure("ready", foreground=TEAL)
        for v in (self.filter, self.scope, self.missing, self.only_failed):
            v.trace_add("write", lambda *_: self.render())

    def render(self):
        self.tree.delete(*self.tree.get_children())
        q = self.filter.get().strip().casefold()
        failed = set(failed_keys(self.rows, self.stats)) if self.acquisition else set()
        for key, r in self.rows.items():
            if self.only_failed.get() and key not in failed:
                continue
            state = self.stats.get("status", {}).get(key, "尚未核对")
            mode = (
                "官网异件"
                if r.get("legacy") and r["mode"] == "online"
                else library.LABELS[r["mode"]]
            )
            if (self.missing.get() and state == "已检索") or self.scope.get() not in (
                library.LABELS[r["mode"]],
                "全部来源",
                mode,
            ):
                continue
            if (
                q
                not in " ".join([key, r["number"], r["title"], r["sha256"]]).casefold()
            ):
                continue
            self.tree.insert(
                "",
                "end",
                iid=key,
                values=(key, r["title"], mode, state),
                tags=("ready",) if state == "已检索" else (),
            )

    def describe(self, event=None):
        keys = self.tree.selection()
        if not keys:
            self.detail.set("选中条目查看核验依据。按住 Ctrl 或 Shift 可多选。")
            return
        r = self.rows[keys[0]]
        extra = ""
        if self.acquisition:
            if urlsplit(r.get("url") or "").path.lower().endswith(".zip"):
                extra += "    官网 ZIP 须核实接收整包的权限。"
            issue = self.stats.get("failure_details", {}).get(keys[0])
            if issue:
                extra += f"    获取失败（{issue}）"
        self.detail.set(
            f"{r['number']}    {r['evidence']}    {r['rights']}{extra}\nSHA-256   {r['sha256']}"
        )

    def open_ref(self, rights):
        keys = self.tree.selection()
        if keys:
            row = self.rows[keys[0]]
            refs = row["basis" if rights else "references"]
            valid = [url for url in refs if library.safe_url(url)]
            if valid:
                if rights and self.acquisition and len(valid) > 1:
                    menu = tk.Menu(self.win, tearoff=False)
                    for n, url in enumerate(valid, 1):
                        menu.add_command(
                            label=f"依据 {n}    {urlsplit(url).hostname}    {urlsplit(url).path[-36:]}",
                            command=lambda target=url: webbrowser.open(target),
                        )
                    menu.tk_popup(self.links.winfo_rootx(), self.links.winfo_rooty())
                elif self.acquisition and urlsplit(valid[0]).path.lower().endswith(
                    ".zip"
                ):
                    if messagebox.askokcancel(
                        "官网压缩包",
                        "浏览器可能直接接收整份官网 ZIP。请仅在已获准接收整包时继续。",
                        default=messagebox.CANCEL,
                    ):
                        webbrowser.open(valid[0])
                else:
                    webbrowser.open(valid[0])
                return
        messagebox.showinfo("标准目录", "请选择一份有公开依据的文件。")

    def maintenance(self):
        p = self.manage
        self.text(p, "保护本机数据", True)
        self.text(
            p,
            "以下操作针对安装页选择的实例。升级和写入标准增量时会短暂停止服务，在新副本验证通过后切换。请先完成正在处理的任务。",
        )
        row = self.row(p)
        for title, action in (
            ("备份本机数据", "backup"),
            ("升级应用", "upgrade"),
            ("核对原件和索引", "verify"),
            ("停止服务", "stop"),
        ):
            self.button(row, title, lambda a=action: self.run(a))
        self.text(p, "校订数据", True)
        self.text(
            p,
            "可选择本人有权使用的 reviewed_tables.json。先在安装页选原件目录，再补件。GB 39800.1 需另附机构授权记录和同目录的 evidence.pdf。"
            if self.public
            else "标准补件会自动按匹配原件生成可复核的校订。另有使用权的用户可选择本人的 reviewed_tables.json。检索仅采用已匹配的记录。",
        )
        self.field(p, "校订文件", self.reviews, "file")
        self.field(p, "机构授权记录", self.permission, "file")
        self.button(
            self.row(p), "按安装页设置补件与校订", lambda: self.run("sync"), True
        )
        self.text(p, "从私人备份恢复", True)
        self.text(
            p,
            "先到安装页指定新的空目录和端口，再选择本人可信的备份目录。备份包含数据库和凭据，不能分享。请勿清理 Docker 外部卷。",
        )
        self.button(self.row(p), "选择私人备份并恢复", lambda: self.run("restore"))

    def refresh(self):
        try:
            path = Path(self.home.get())
            name = read(path / "current.json")["name"]
            if not name.startswith("ohkb-") or Path(name).name != name:
                raise ValueError()
            stats = read(path / "instances" / name / "coverage.json")
            self.stats = stats if stats["catalog"] == self.data["version"] else {}
        except (OSError, ValueError, KeyError):
            self.stats = {}
        if self.stats:
            failure_note = (
                f" · 获取失败 {len(failed_keys(self.rows, self.stats))}"
                if self.acquisition
                else ""
            )
            self.coverage.set(
                f"可检索  {self.stats['searchable']} / {self.stats['total']} · 官网异件 {len(self.stats.get('variants', []))}     ·     人工校订 {self.stats.get('bound_reviews', '待核')} / {self.stats['expected_reviews']} · 核表 {self.stats.get('native_tables', '待核')}"
                f" · 限值序号 {self.stats.get('grids', {}).get('serials', 0)} · 分级表 {self.stats.get('grids', {}).get('grading', 0)}"
                + failure_note
            )
        else:
            self.coverage.set(f"参考目录   {self.data['total']} 份   ·   实例待核对")
        installed = (Path(self.home.get()) / "current.json").is_file()
        self.install.configure(state="disabled" if self.busy or installed else "normal")
        self.start.configure(
            state="disabled" if self.busy or not installed else "normal"
        )
        self.render()

    def close(self):
        if self.busy:
            messagebox.showinfo(
                "操作进行中", "请等待完成后再关闭，避免中断数据备份或切换。"
            )
        else:
            self.win.destroy()

    def run(self, action):
        if self.busy:
            return
        try:
            self.prepare(action)
        except (ValueError, OSError, KeyError) as exc:
            messagebox.showwarning("请检查设置", str(exc))

    def prepare(self, action):
        library.check(self.home.get().strip(), "请先选择实例目录")
        home = Path(self.home.get()).resolve()
        installed = (home / "current.json").is_file()
        new = action in ("install", "restore") or (action == "check" and not installed)
        library.check(new or installed, "请先安装，或选择已有实例的目录")
        port = int(self.port.get()) if new else 18080
        args = [
            "sync" if action in ("selected", "retry") else action,
            "--home",
            str(home),
        ]
        acquire = self.acquisition is True
        retry = action == "retry"
        library.check(not retry or acquire, "当前安装包不提供官网重试")
        pwd = None
        if new:
            args.extend(["--port", str(port)])
        if action == "install":
            pwd = self.pwd.get()
            library.check(
                len(pwd) >= 12
                and pwd.strip()
                and pwd == self.confirm.get()
                and not any(c in pwd for c in "\r\n"),
                "两次密码必须一致且至少 12 个字符",
            )
            args.append("--password-stdin")
        if action == "restore":
            path = filedialog.askdirectory(
                title="选择包含 receipt.json 和 private.tar 的可信备份"
            )
            if not path:
                return
            args.extend(["--backup", path])
        if action in ("install", "sync", "selected"):
            if self.folder.get():
                args.extend(["--folder", self.folder.get()])
            if self.permission.get():
                args.extend(["--gb-license", self.permission.get()])
            if self.reviews.get():
                args.extend(["--reviews", self.reviews.get()])
        if action in ("install", "sync", "selected", "retry"):
            selected = ()
            if retry:
                selected = failed_keys(self.rows, self.stats)
                library.check(selected, "没有待重试的官网条目，请先核对完整度。")
                # Pin the set shown in the consent dialog. Another process
                # could have updated coverage.json before the CLI locks home.
                args.extend(["--retry-failed", "--ids", *selected])
            elif action == "selected" or (acquire and self.only_selected.get()):
                selected = list(self.tree.selection())
                library.check(selected, "请在目录选中需要的文件")
                library.check(
                    any(self.rows[k]["mode"] != "catalog" for k in selected),
                    "所选项只核对元数据，不自动获取",
                )
                if action == "install":
                    selected.extend(
                        key
                        for key, row in self.rows.items()
                        if row["mode"] == "bundle" and key not in selected
                    )
                args.extend(["--ids", *selected])
            if acquire:
                if retry or self.online.get():
                    candidates = [
                        (key, self.rows[key])
                        for key in selected or self.rows
                        if self.rows[key]["mode"] == "online"
                    ]
                    if candidates:
                        limit = self.batch.get()
                        library.check(
                            limit in ("5", "10", "30", "全部"), "请选择有效的下载上限"
                        )
                        if not confirm_acquisition(self.win, candidates, limit, retry):
                            return
                        args.extend(
                            [
                                "--official",
                                "--confirm-rights",
                                "--confirmed-catalog",
                                self.catalog_digest,
                            ]
                        )
                        if limit != "全部":
                            args.extend(["--limit", limit])
            elif not self.public:
                should_fetch = (
                    any(self.rows[k]["mode"] == "online" for k in selected)
                    if action == "selected"
                    else self.online.get()
                )
                if should_fetch:
                    if not messagebox.askokcancel(
                        "从官网获取",
                        "请确认已获准从相应官网自动下载、接收可能包含多项的完整 ZIP、本地保存并建立检索索引，且仅按许可用途使用。第 487 项不自动下载。软件不授予权利，商业报告和再分发须另核。",
                    ):
                        return
                    args.extend(["--official", "--confirm-rights"])
                    if action != "selected" and self.batch.get() != "全部":
                        args.extend(["--limit", self.batch.get()])
        if action in ("install", "restore", "start"):
            args.append("--open")
        if action in ("upgrade", "sync", "selected", "retry", "backup", "stop"):
            if not messagebox.askokcancel(
                "本机维护",
                f"本次操作可能暂时停止服务。请确认没有正在编辑的任务。\n\n实例目录  {home}",
            ):
                return
        self.tabs.select(self.output)
        self.pwd.set("")
        self.confirm.set("")
        self.busy = True
        for b in self.actions:
            b.configure(state="disabled")
        self.progress.start(14)
        self.status.set("正在核验环境，请保持 Docker 运行")

        def work():
            try:
                self.queue.put(("line", preflight(self.bundle, home, port, new)))
                if action != "check":
                    launch(self.bundle, args, pwd, self.queue)
                self.queue.put(("done", "操作已完成。可在标准目录查看当前覆盖情况。"))
            except Exception as exc:
                self.queue.put(("error", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        while not self.queue.empty():
            kind, line = self.queue.get_nowait()
            self.status.set(line[:80])
            self.log.configure(state="normal")
            self.log.insert("end", line + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")
            if kind in ("done", "error"):
                self.busy = False
                self.progress.stop()
                for btn in self.actions:
                    btn.configure(state="normal")
                self.refresh()
                if kind == "error":
                    messagebox.showerror("操作未完成", line)
        self.win.after(120, self.poll)


if __name__ == "__main__":
    root = tk.Tk()
    smoke = sys.argv[1:] == ["--self-test"]
    if smoke:
        root.withdraw()
    try:
        ui = Wizard(root, BASE)
        if smoke:
            root.update_idletasks()
            library.check(
                len(ui.tree.get_children()) == ui.data["total"], "目录清单不完整"
            )
            ui.scope.set("随包提供")
            for row in ui.rows.values():
                if row["mode"] == "bundle":
                    library.public_path(BASE, row)
            library.check(
                library.sha(BASE / "OHKB.exe") == read(BASE / "release.json")["cli"],
                "缺少命令行程序",
            )
            root.destroy()
        else:
            root.mainloop()
    except Exception as exc:
        if not smoke:
            messagebox.showerror("安装向导无法启动", str(exc))
        root.destroy()
        sys.exit(1)
