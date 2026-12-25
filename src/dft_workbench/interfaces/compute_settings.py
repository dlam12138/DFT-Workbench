"""Desktop editor for trusted local Slurm profiles."""

from __future__ import annotations

import re
import sys
import tkinter as tk
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from tkinter import filedialog, font, messagebox, simpledialog, ttk
from typing import Any

from pydantic import ValidationError

from ..compute_admin.config import (
    ID_PATTERN,
    ComputeConfig,
    ComputeConfigSnapshot,
    ComputeProfile,
    compute_config_path,
    load_compute_config_snapshot,
    save_compute_config,
    validate_input_set,
)
from ..compute_admin.service import ComputeService
from ..core.config import Config
from ..core.errors import ErrorCode, WorkbenchError

_BACKGROUND = "#eaf0f2"
_INK = "#183235"
_MUTED = "#486369"
_ACCENT = "#096b5c"
_ERROR = "#a22923"
_SSH_DIR = Path.home() / ".ssh"
_PATH_HINT = "填写服务器上的绝对路径，以 / 开头，路径中不含空格。"
_ALIAS_HINT = "别名最多 64 字符，使用小写字母、数字、连字符或下划线，以字母或数字开头。"
_STALE_HINT = "compute.toml 已变化。请重新载入后再保存。"
_UNREADABLE_HINT = "无法读取 compute.toml。请检查文件格式和读取权限，然后重新载入。"

_CONNECTION_FIELDS = (
    ("profile_id", "站点别名 *"),
    ("host", "服务器地址 *"),
    ("port", "SSH 端口"),
    ("user", "SSH 用户名 *"),
    ("known_hosts", "主机公钥文件 *"),
    ("identity_file", "SSH 身份文件"),
)
_JOB_FIELDS = (
    ("partition", "Slurm 分区 *"),
    ("account", "Slurm 计费账号"),
    ("remote_run_root", "远端作业目录 *"),
    ("vasp_executable", "VASP 程序 *"),
)
_LIMIT_FIELDS = (
    ("max_nodes", "节点数"),
    ("max_mpi_ranks", "MPI 进程总数"),
    ("max_threads_per_rank", "每进程线程数"),
    ("max_memory_mib_per_node", "每节点内存 (MiB)"),
    ("max_walltime_min", "作业时限 (分钟)"),
    ("timeout_seconds", "SSH 超时 (秒)"),
    ("max_result_mib", "结果取回总量 (MiB)"),
)
_INTEGER_FIELDS = {"port", *(name for name, _label in _LIMIT_FIELDS)}
_STACK_HINT = "可选，留空沿用站点默认；可填 unlimited 或 8192–67108864（例如 102400）。"
_ENV_SCRIPT_HINT = "可选，如 /opt/intel/oneapi/setvars.sh；须为服务器绝对路径且不含空格。"
_ACCOUNTING_HINT = "默认 sacct；若站点关闭 slurmdbd 记账，可选 scontrol_marker。"
_CHECK_NAMES = {
    "run_root": "远端作业目录",
    "input_dir": "输入目录",
    "vasp_executable": "VASP 程序",
    "env_setup_script": "环境初始化脚本",
    "mpirun": "MPI 启动器 (mpirun)",
    "srun": "Slurm 启动器 (srun)",
    "partition_up": "Slurm 分区状态",
    "queue_query": "队列查询",
    "accounting_query": "记账查询",
    "scontrol": "状态查询 (scontrol)",
}
_OUTCOMES = {"ok": "通过", "failed": "未通过", "skipped": "已跳过"}


def _run_site_check(
    config: Config,
    profile_id: str,
    input_id: str | None,
    revision: str | None,
    results: SimpleQueue[dict[str, Any] | WorkbenchError],
) -> None:
    try:
        result = ComputeService(config).check(profile_id, input_id, expected_revision=revision)
    except WorkbenchError as exc:
        results.put(exc)
    except Exception:
        results.put(WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "Could not complete the site check."))
    else:
        results.put(result)


def _configure_styles(root: tk.Tk) -> None:
    font_options: dict[str, Any] = {"size": 10}
    if sys.platform == "win32":
        font_options["family"] = "Microsoft YaHei UI"
    font.nametofont("TkDefaultFont", root=root).configure(**font_options)
    font.nametofont("TkTextFont", root=root).configure(**font_options)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background="#ffffff", foreground=_INK)
    style.configure("TButton", background="#f4f8f8", padding=(12, 6))
    style.map("TButton", background=[("active", "#dfefec")])
    style.configure("Save.TButton", background=_ACCENT, foreground="#ffffff")
    style.map("Save.TButton", background=[("active", "#07584c"), ("disabled", "#91aaa7")])
    style.configure("TEntry", padding=(8, 6))
    style.configure("TCombobox", padding=(8, 5))
    style.configure("TNotebook", background=_BACKGROUND, borderwidth=0)
    style.configure("TNotebook.Tab", background="#dce7e9", padding=(16, 8))
    style.map("TNotebook.Tab", background=[("selected", "#ffffff")])
    style.configure("Treeview", rowheight=max(25, font.nametofont("TkDefaultFont", root=root).metrics("linespace") + 8))
    style.map("Treeview", background=[("selected", _ACCENT)], foreground=[("selected", "#ffffff")])


class _InputSetDialog(simpledialog.Dialog):
    def __init__(self, parent: tk.Tk, inputs: dict[str, str], selected: str | None) -> None:
        self.inputs = inputs
        self.selected = selected
        self.name = tk.StringVar(parent, selected or "")
        self.path = tk.StringVar(parent, inputs[selected] if selected else "")
        super().__init__(parent, "编辑输入集合" if selected else "添加输入集合")

    def body(self, body: tk.Frame) -> ttk.Entry:
        ttk.Label(body, text="输入别名").grid(row=0, column=0, sticky="w", padx=(0, 12), pady=5)
        name = ttk.Entry(body, textvariable=self.name, width=44)
        name.grid(row=0, column=1, sticky="ew", pady=5)
        ttk.Label(body, text="服务器上的目录").grid(row=1, column=0, sticky="w", padx=(0, 12), pady=5)
        path = ttk.Entry(body, textvariable=self.path, width=44)
        path.grid(row=1, column=1, sticky="ew", pady=5)
        ttk.Label(body, text=_PATH_HINT, foreground=_MUTED).grid(row=2, column=1, sticky="w", pady=(2, 4))
        return path if self.selected else name

    def buttonbox(self) -> None:
        row = ttk.Frame(self, padding=(8, 0, 8, 8))
        row.pack(fill="x")
        ttk.Button(row, text="确认", command=self.ok, style="Save.TButton").pack(side="right")
        ttk.Button(row, text="取消", command=self.cancel).pack(side="right", padx=(0, 8))
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def validate(self) -> bool:
        name = self.name.get().strip()
        if name != self.selected and name in self.inputs:
            messagebox.showerror("输入别名已存在", "请选择另一个别名。", parent=self)
            return False
        try:
            validate_input_set(name, self.path.get().strip())
        except ValueError:
            messagebox.showerror("请检查输入集合", f"{_ALIAS_HINT}\n{_PATH_HINT}", parent=self)
            return False
        return True

    def apply(self) -> None:
        self.result = (self.name.get().strip(), self.path.get().strip())


class _ComputeSettings:
    def __init__(self, root: tk.Tk, config: Config) -> None:
        self.root = root
        self.config = config
        self.snapshot: ComputeConfigSnapshot | None = None
        self.profile_id: str | None = None
        self.variables: dict[str, tk.StringVar] = {}
        self.entries: dict[str, tuple[ttk.Entry | ttk.Combobox, ttk.Frame, str]] = {}
        self.check_result: SimpleQueue[dict[str, Any] | WorkbenchError] = SimpleQueue()
        self.poll_id: str | None = None
        _configure_styles(root)
        root.title("DFT Workbench · 服务器设置")
        root.configure(background=_BACKGROUND)
        root.geometry("930x680")
        root.minsize(760, 625)
        root.protocol("WM_DELETE_WINDOW", self._close)
        root.bind("<Control-s>", self._save_shortcut)
        self._build()
        self._show_profile(None)
        self._reload()

    def _build(self) -> None:
        header = tk.Frame(self.root, background="#173e41", padx=26, pady=15)
        header.pack(fill="x")
        tk.Label(header, text="DFT Workbench", background="#173e41", foreground="#b6d9d1").pack(anchor="w")
        family = font.nametofont("TkDefaultFont", root=self.root).actual("family")
        tk.Label(
            header, text="服务器设置", font=(family, 20, "bold"), background="#173e41", foreground="#ffffff"
        ).pack(anchor="w")

        toolbar = ttk.Frame(self.root, padding=(24, 10))
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="已保存的站点").pack(side="left", padx=(0, 12))
        self.profile_picker = ttk.Combobox(toolbar, state="readonly", width=21)
        self.profile_picker.pack(side="left")
        self.profile_picker.bind("<<ComboboxSelected>>", self._switch_profile)
        ttk.Button(toolbar, text="新增站点", command=self._new_profile).pack(side="left", padx=10)
        ttk.Button(toolbar, text="重新载入", command=self._reload).pack(side="right")

        footer = ttk.Frame(self.root, padding=(24, 8, 24, 10))
        footer.pack(side="bottom", fill="x")
        self.status = ttk.Label(footer, wraplength=475, foreground=_MUTED)
        self.status.pack(side="left", fill="x", expand=True)
        self.save_button = ttk.Button(footer, text="保存站点", command=self._save, style="Save.TButton")
        self.save_button.pack(side="right")
        self.check_button = ttk.Button(footer, text="只读预检", command=self._start_check)
        self.check_button.pack(side="right", padx=10)
        path_row = ttk.Label(
            self.root, text=str(compute_config_path(self.config.home)), foreground=_MUTED, padding=(24, 4)
        )
        path_row.pack(side="bottom", fill="x")

        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill="both", expand=True, padx=22, pady=(12, 8))
        self.tabs.enable_traversal()
        ssh = self._tab("SSH 连接")
        self._make_fields(ssh, _CONNECTION_FIELDS[:4])
        ttk.Label(ssh, text="认证方式   SSH 公钥", foreground=_ACCENT).grid(
            row=4, column=1, sticky="w", pady=(8, 4)
        )
        self._make_fields(ssh, _CONNECTION_FIELDS[4:], start=5)
        ttk.Label(
            ssh,
            text="选择包含已核验主机公钥的 known_hosts。将你的公钥登记到集群后，可选择本机密钥文件，"
            "或选择与 ssh-agent 中已加载密钥匹配的公钥文件。",
            foreground=_MUTED,
            wraplength=555,
            justify="left",
        ).grid(row=7, column=1, columnspan=2, sticky="w", pady=(7, 0))

        jobs = self._tab("作业与输入")
        self._make_fields(jobs, _JOB_FIELDS)
        ttk.Label(jobs, text=_PATH_HINT, foreground=_MUTED).grid(row=4, column=1, sticky="w", pady=(2, 4))
        self._make_inputs(jobs)

        limits = self._tab("资源限额")
        self._make_fields(limits, _LIMIT_FIELDS)

        runtime = self._tab("运行环境")
        self._make_runtime_fields(runtime)

    def _tab(self, title: str) -> ttk.Frame:
        tab = ttk.Frame(self.tabs, padding=(22, 12))
        tab.columnconfigure(1, weight=1)
        self.tabs.add(tab, text=title)
        return tab

    def _make_fields(self, tab: ttk.Frame, fields: tuple[tuple[str, str], ...], *, start: int = 0) -> None:
        for row, (name, label) in enumerate(fields, start):
            ttk.Label(tab, text=label).grid(row=row, column=0, padx=(0, 15), pady=2, sticky="w")
            value = tk.StringVar(self.root)
            entry = ttk.Entry(tab, textvariable=value)
            entry.grid(row=row, column=1, pady=2, sticky="ew")
            self.variables[name] = value
            self.entries[name] = (entry, tab, label.removesuffix(" *"))
            if name in {"known_hosts", "identity_file"}:
                ttk.Button(tab, text="浏览…", command=lambda field=name: self._browse(field)).grid(
                    row=row, column=2, sticky="e", padx=(8, 0), pady=2
                )

    def _make_runtime_fields(self, tab: ttk.Frame) -> None:
        rows: list[tuple[str, str, tuple[str, ...] | None, str | None]] = [
            ("mpi_launcher", "MPI 启动方式", ("srun", "mpirun"), None),
            ("env_setup_script", "环境初始化脚本", None, _ENV_SCRIPT_HINT),
            ("stack_limit", "栈限制 (KiB / unlimited)", None, _STACK_HINT),
            ("accounting_mode", "终态查询方式", ("sacct", "scontrol_marker"), _ACCOUNTING_HINT),
        ]
        grid_row = 0
        for name, label, choices, hint in rows:
            ttk.Label(tab, text=label).grid(row=grid_row, column=0, padx=(0, 15), pady=4, sticky="w")
            value = tk.StringVar(self.root)
            widget: ttk.Entry | ttk.Combobox
            if choices is not None:
                widget = ttk.Combobox(tab, textvariable=value, values=choices, state="readonly")
            else:
                widget = ttk.Entry(tab, textvariable=value)
            widget.grid(row=grid_row, column=1, pady=4, sticky="ew")
            self.variables[name] = value
            self.entries[name] = (widget, tab, label)
            grid_row += 1
            if hint is not None:
                ttk.Label(tab, text=hint, foreground=_MUTED, wraplength=540, justify="left").grid(
                    row=grid_row, column=1, sticky="w", pady=(0, 6)
                )
                grid_row += 1

    def _make_inputs(self, tab: ttk.Frame) -> None:
        buttons = ttk.Frame(tab)
        buttons.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(8, 3))
        ttk.Label(buttons, text="输入集合").pack(side="left")
        ttk.Button(buttons, text="移除", command=self._remove_input).pack(side="right")
        ttk.Button(buttons, text="编辑", command=lambda: self._edit_input(edit=True)).pack(side="right", padx=6)
        ttk.Button(buttons, text="添加", command=self._edit_input).pack(side="right")

        table = ttk.Frame(tab)
        table.grid(row=6, column=0, columnspan=3, sticky="nsew")
        tab.rowconfigure(6, weight=1)
        self.inputs = ttk.Treeview(table, columns=("alias", "path"), show="headings", selectmode="browse", height=3)
        self.inputs.heading("alias", text="输入别名")
        self.inputs.heading("path", text="服务器上的目录")
        self.inputs.column("alias", width=125, minwidth=80, stretch=False)
        self.inputs.column("path", width=400, minwidth=160)
        self.inputs.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.inputs.yview)
        scrollbar.pack(side="right", fill="y")
        self.inputs.configure(yscrollcommand=scrollbar.set)

    def _browse(self, name: str) -> None:
        variable = self.variables[name]
        current = Path(variable.get())
        directory = current.parent if current.is_absolute() else _SSH_DIR
        selected = filedialog.askopenfilename(parent=self.root, initialdir=directory, title=self.entries[name][2])
        if selected:
            variable.set(selected)

    def _input_sets(self) -> dict[str, str]:
        return {name: self.inputs.set(name, "path") for name in self.inputs.get_children()}

    def _selected_input(self) -> str | None:
        return next(iter(self.inputs.selection()), None)

    def _edit_input(self, *, edit: bool = False) -> None:
        selected = self._selected_input() if edit else None
        if edit and selected is None:
            self._status("请先选择要编辑的输入集合。", error=True)
            return
        dialog = _InputSetDialog(self.root, self._input_sets(), selected)
        if dialog.result is not None:
            name, path = dialog.result
            if selected is not None:
                self.inputs.delete(selected)
            self.inputs.insert("", "end", iid=name, values=(name, path))
            self.inputs.selection_set(name)
            self.inputs.see(name)

    def _remove_input(self) -> None:
        selected = self._selected_input()
        if selected is None:
            self._status("请先选择要移除的输入集合。", error=True)
            return
        self.inputs.delete(selected)

    def _status(self, text: str, *, error: bool = False) -> None:
        self.status.configure(text=text, foreground=_ERROR if error else _MUTED)

    def _draft(self) -> tuple[tuple[str, ...], dict[str, str]]:
        return tuple(value.get() for value in self.variables.values()), self._input_sets()

    def _can_discard(self) -> bool:
        return self._draft() == self.original or messagebox.askyesno(
            "放弃修改", "当前站点还有未保存的修改。要放弃这些修改吗？", parent=self.root
        )

    def _show_profile(self, profile_id: str | None) -> None:
        profiles = self.snapshot.config.profiles if self.snapshot else {}
        self.profile_id = profile_id
        profile = profiles.get(profile_id)
        self.profile_picker.configure(values=tuple(sorted(profiles)))
        self.profile_picker.set(profile_id or "选择已保存的站点")
        self.entries["profile_id"][0].configure(state="readonly" if profile_id else "normal")
        self.variables["profile_id"].set(profile_id or "")
        for name, field in ComputeProfile.model_fields.items():
            if name in {"input_sets", "potcar_libraries"}:
                continue
            value = getattr(profile, name) if profile else (None if field.is_required() else field.default)
            self.variables[name].set("" if value is None else str(value))
        known_hosts = _SSH_DIR / "known_hosts"
        if profile is None and known_hosts.is_file():
            self.variables["known_hosts"].set(str(known_hosts))
        self.inputs.delete(*self.inputs.get_children())
        if profile is not None:
            for name, path in profile.input_sets.items():
                self.inputs.insert("", "end", iid=name, values=(name, path))
        self.original = self._draft()
        self._status("")

    def _switch_profile(self, _event: tk.Event) -> None:
        selected = self.profile_picker.get()
        if selected == self.profile_id:
            return
        if self._can_discard():
            self._show_profile(selected)
        else:
            self.profile_picker.set(self.profile_id or "选择已保存的站点")

    def _new_profile(self) -> None:
        if self._can_discard():
            self._show_profile(None)
            self.tabs.select(0)
            self.entries["profile_id"][0].focus_set()

    def _reload(self) -> None:
        if not self._can_discard():
            return
        try:
            snapshot = load_compute_config_snapshot(self.config.home)
        except WorkbenchError:
            self._status(_UNREADABLE_HINT, error=True)
            return
        self.snapshot = snapshot
        profiles = snapshot.config.profiles
        self._show_profile(self.profile_id if self.profile_id in profiles else next(iter(sorted(profiles)), None))
        if not profiles:
            self._status("填写 SSH 连接和作业信息，然后保存站点。")

    def _field_error(self, field: str, message: str | None = None) -> None:
        entry, tab, label = self.entries[field]
        self.tabs.select(tab)
        entry.focus_set()
        self._status(message or f"请检查“{label}”中的值。", error=True)

    def _form_profile(self) -> ComputeProfile | None:
        existing_profile = self.snapshot.config.profiles.get(self.profile_id) if self.snapshot and self.profile_id else None
        data: dict[str, Any] = {
            "input_sets": self._input_sets(),
            "potcar_libraries": dict(existing_profile.potcar_libraries) if existing_profile is not None else {},
        }
        for name, field in ComputeProfile.model_fields.items():
            if name in {"input_sets", "potcar_libraries"}:
                continue
            text = self.variables[name].get().strip()
            if name == "mpi_launcher":
                text = text or "srun"
                if text != "srun":
                    data[name] = text
                continue
            if name == "accounting_mode":
                text = text or "sacct"
                if text != "sacct":
                    data[name] = text
                continue
            if name == "stack_limit":
                if not text:
                    continue
                if text == "unlimited":
                    data[name] = "unlimited"
                else:
                    try:
                        data[name] = int(text)
                    except ValueError:
                        self._field_error(name, _STACK_HINT)
                        return None
                continue
            if not text:
                if field.is_required():
                    self._field_error(name, f"请填写“{self.entries[name][2]}”。")
                    return None
                continue
            try:
                data[name] = int(text) if name in _INTEGER_FIELDS else text
            except ValueError:
                self._field_error(name, f"“{self.entries[name][2]}”需要填写整数。")
                return None
        try:
            return ComputeProfile.model_validate(data)
        except ValidationError as exc:
            issue = exc.errors(include_input=False)[0]
            field = issue["loc"][0]
            if field == "input_sets":
                self.tabs.select(1)
                self._status("请检查输入集合，单个站点最多可以登记 128 项。", error=True)
            elif field in {"remote_run_root", "vasp_executable", "env_setup_script"}:
                self._field_error(field, _PATH_HINT)
            elif field == "stack_limit":
                self._field_error(field, _STACK_HINT)
            elif field in {"known_hosts", "identity_file"}:
                self._field_error(field, "请选择本机文件或填写绝对路径。")
            elif issue["type"] in {"greater_than_equal", "less_than_equal"}:
                label = self.entries[field][2]
                self._field_error(field, f"请调整“{label}”，超出了允许范围。")
            else:
                self._field_error(field)
            return None

    def _save_shortcut(self, _event: tk.Event) -> str:
        self._save()
        return "break"

    def _save(self) -> None:
        if self.snapshot is None:
            self._status("请先修复 compute.toml 并重新载入。", error=True)
            return
        if self.profile_id is not None and self._draft() == self.original:
            try:
                load_compute_config_snapshot(self.config.home).require_revision(self.snapshot.revision)
            except WorkbenchError as exc:
                self._status(_STALE_HINT if exc.code == ErrorCode.OUTPUT_EXISTS else _UNREADABLE_HINT, error=True)
                return
            self._status("当前站点的修改已保存。")
            return
        name = self.variables["profile_id"].get().strip()
        if re.fullmatch(ID_PATTERN, name) is None:
            self._field_error("profile_id", _ALIAS_HINT)
            return
        if name != self.profile_id and name in self.snapshot.config.profiles:
            self._field_error("profile_id", "站点别名已存在，请选择已保存的站点进行编辑。")
            return
        profile = self._form_profile()
        if profile is None:
            return
        try:
            candidate = ComputeConfig(schema_version="1.0", profiles={**self.snapshot.config.profiles, name: profile})
            self.snapshot = save_compute_config(self.config.home, candidate, expected_revision=self.snapshot.revision)
        except ValidationError:
            self._status("最多可以登记 128 个站点。", error=True)
        except WorkbenchError as exc:
            message = (
                _STALE_HINT
                if exc.code == ErrorCode.OUTPUT_EXISTS
                else "保存失败。请检查配置文件的状态和写入权限，然后重试。"
            )
            self._status(message, error=True)
        else:
            self._show_profile(name)
            self._status("已保存站点设置。")

    def _start_check(self) -> None:
        if self.poll_id is not None:
            return
        if self.snapshot is None or self.profile_id is None or self._draft() != self.original:
            self._status("请先保存站点，再进行预检。", error=True)
            return
        inputs = self._input_sets()
        input_id = self._selected_input()
        if input_id is None and len(inputs) == 1:
            input_id = next(iter(inputs))
        scope = input_id or "仅站点"
        self.check_button.state(["disabled"])
        self._status(f"正在预检 {self.profile_id} / {scope}…")
        Thread(
            target=_run_site_check,
            args=(self.config, self.profile_id, input_id, self.snapshot.revision, self.check_result),
        ).start()
        self.poll_id = self.root.after(100, self._poll_check)

    def _poll_check(self) -> None:
        try:
            result = self.check_result.get_nowait()
        except Empty:
            self.poll_id = self.root.after(100, self._poll_check)
            return
        self.poll_id = None
        self.check_button.state(["!disabled"])
        if isinstance(result, WorkbenchError):
            messages = {
                ErrorCode.OUTPUT_EXISTS: "compute.toml 已变化，请重新载入后再预检。",
                ErrorCode.CONFIG_INVALID: "请检查配置文件及本机 known_hosts 和身份文件路径。",
                ErrorCode.COMPUTE_SSH_FAILED: "SSH 预检失败。请核对地址、端口、用户名和公钥认证。",
            }
            self._status(messages.get(result.code, "站点预检失败，请核对站点和输入集合。"), error=True)
            return
        checks = result["checks"]
        passed = sum(outcome == "ok" for outcome in checks.values())
        scope = result["input_set_id"] or "仅站点"
        title = f"{result['profile_id']} / {scope} · {passed}/{len(checks)} 项通过"
        details = "\n".join(f"{_CHECK_NAMES.get(name, name)}    {_OUTCOMES[outcome]}" for name, outcome in checks.items())
        self._status(title, error=not result["ok"])
        show = messagebox.showinfo if result["ok"] else messagebox.showwarning
        show("站点预检结果", f"{title}\n\n{details}", parent=self.root)

    def _close(self) -> None:
        if self._can_discard():
            if self.poll_id is not None:
                self.root.after_cancel(self.poll_id)
            self.root.destroy()


def open_compute_settings(config: Config) -> None:
    try:
        root = tk.Tk()
    except tk.TclError:
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The settings window needs a desktop session with Tk.") from None
    _ComputeSettings(root, config)
    root.mainloop()
