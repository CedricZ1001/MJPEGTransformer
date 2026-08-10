"""MP4 转裸 MJPEG 的 Windows 图形界面入口。"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from converter import ConversionOptions, ConversionResult, ConversionSummary, ExitCode, convert_all
from ffmpeg_runner import FfmpegUnavailableError, locate_tools

WINDOW_TITLE = "MP4 转 MJPEG"
DEFAULT_QUALITY = 3
SINGLE_MODE = "single"
FOLDER_MODE = "folder"


@dataclass(frozen=True)
class GuiEvent:
    kind: str
    payload: object | None = None


@dataclass
class BatchProgress:
    total: int = 0
    completed: int = 0
    active_source: Path | None = None
    active_fraction: float | None = 0.0
    succeeded: int = 0
    skipped: int = 0
    failed: int = 0
    cancelled: int = 0

    def reset(self) -> None:
        self.total = 0
        self.completed = 0
        self.active_source = None
        self.active_fraction = 0.0
        self.succeeded = 0
        self.skipped = 0
        self.failed = 0
        self.cancelled = 0

    def overall_percent(self) -> float:
        if self.total == 0:
            return 0.0
        fraction = self.active_fraction or 0.0
        return min(100.0, (self.completed + fraction) * 100 / self.total)

    def record_result(self, result: ConversionResult) -> None:
        self.completed += 1
        if result.status == "success":
            self.succeeded += 1
        elif result.status == "skipped":
            self.skipped += 1
        elif result.exit_code == ExitCode.CANCELLED:
            self.cancelled += 1
        else:
            self.failed += 1
        self.active_fraction = 0.0


def build_options(
    mode: str,
    source: Path,
    destination: Path,
    recursive: bool,
    overwrite: bool,
    quality: int,
) -> ConversionOptions:
    """将 GUI 表单值映射为可供单文件和批处理共用的转换选项。"""
    if mode == FOLDER_MODE:
        return ConversionOptions(source, None, destination, recursive, overwrite, quality, True)
    return ConversionOptions(source, destination, None, False, overwrite, quality, True)


class MjpegApplication:
    """负责主线程 UI 与后台转换线程之间的协调。"""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(WINDOW_TITLE)
        self.root.minsize(720, 460)
        self.events: queue.Queue[GuiEvent] = queue.Queue()
        self.cancel_event: threading.Event | None = None
        self.worker: threading.Thread | None = None
        self.mode = tk.StringVar(value=SINGLE_MODE)
        self.input_path = tk.StringVar()
        self.output_path = tk.StringVar()
        self.recursive = tk.BooleanVar(value=True)
        self.overwrite = tk.BooleanVar(value=False)
        self.status_text = tk.StringVar(value="请选择一个 MP4 文件，或切换到文件夹批量模式。")
        self.progress_value = tk.DoubleVar(value=0)
        self.batch_progress = BatchProgress()
        self._create_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._drain_events)

    def _create_widgets(self) -> None:
        container = ttk.Frame(self.root, padding=16)
        container.grid(sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        container.columnconfigure(1, weight=1)
        container.rowconfigure(7, weight=1)

        modes = ttk.LabelFrame(container, text="转换模式", padding=(10, 6))
        modes.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 12))
        self.single_radio = ttk.Radiobutton(modes, text="单个 MP4 文件", variable=self.mode, value=SINGLE_MODE, command=self._change_mode)
        self.single_radio.grid(row=0, column=0, padx=(0, 20))
        self.folder_radio = ttk.Radiobutton(modes, text="文件夹批量转换", variable=self.mode, value=FOLDER_MODE, command=self._change_mode)
        self.folder_radio.grid(row=0, column=1)

        self.input_label = ttk.Label(container, text="输入 MP4：")
        self.input_label.grid(row=1, column=0, sticky="w", pady=(0, 10))
        self.input_entry = ttk.Entry(container, textvariable=self.input_path)
        self.input_entry.grid(row=1, column=1, sticky="ew", padx=(8, 8), pady=(0, 10))
        self.input_button = ttk.Button(container, text="选择 MP4 文件", command=self._choose_input)
        self.input_button.grid(row=1, column=2, sticky="e", pady=(0, 10))

        self.output_label = ttk.Label(container, text="导出位置：")
        self.output_label.grid(row=2, column=0, sticky="w", pady=(0, 10))
        self.output_entry = ttk.Entry(container, textvariable=self.output_path)
        self.output_entry.grid(row=2, column=1, sticky="ew", padx=(8, 8), pady=(0, 10))
        self.output_button = ttk.Button(container, text="选择导出位置", command=self._choose_output)
        self.output_button.grid(row=2, column=2, sticky="e", pady=(0, 10))

        self.options_frame = ttk.Frame(container)
        self.options_frame.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(0, 10))
        ttk.Label(self.options_frame, text="JPEG 质量：").grid(row=0, column=0, sticky="w")
        self.quality = tk.IntVar(value=DEFAULT_QUALITY)
        self.quality_spinbox = ttk.Spinbox(self.options_frame, from_=2, to=31, textvariable=self.quality, width=8)
        self.quality_spinbox.grid(row=0, column=1, padx=(8, 18), sticky="w")
        self.recursive_check = ttk.Checkbutton(self.options_frame, text="递归扫描子文件夹", variable=self.recursive)
        self.recursive_check.grid(row=0, column=2, padx=(0, 18), sticky="w")
        self.overwrite_check = ttk.Checkbutton(self.options_frame, text="覆盖已有 .mjpeg 输出", variable=self.overwrite)
        self.overwrite_check.grid(row=0, column=3, sticky="w")

        self.format_note = ttk.Label(container, text="输出固定为 360×360 的裸 MJPEG：无 AVI 容器、无音频。")
        self.format_note.grid(row=4, column=0, columnspan=3, sticky="w", pady=(0, 8))

        self.progress = ttk.Progressbar(container, variable=self.progress_value, maximum=100, mode="determinate")
        self.progress.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        ttk.Label(container, textvariable=self.status_text).grid(row=6, column=0, columnspan=3, sticky="w", pady=(0, 8))

        self.log = tk.Text(container, height=11, wrap="word", state="disabled")
        self.log.grid(row=7, column=0, columnspan=3, sticky="nsew", pady=(0, 12))

        actions = ttk.Frame(container)
        actions.grid(row=8, column=0, columnspan=3, sticky="e")
        self.start_button = ttk.Button(actions, text="开始转换", command=self._start_conversion)
        self.start_button.grid(row=0, column=0, padx=(0, 8))
        self.cancel_button = ttk.Button(actions, text="取消", command=self._cancel_conversion, state="disabled")
        self.cancel_button.grid(row=0, column=1)
        self._change_mode()

    def _change_mode(self) -> None:
        is_folder = self.mode.get() == FOLDER_MODE
        self.input_label.configure(text="输入文件夹：" if is_folder else "输入 MP4：")
        self.input_button.configure(text="选择输入文件夹" if is_folder else "选择 MP4 文件")
        self.output_label.configure(text="输出根目录：" if is_folder else "导出位置：")
        self.output_button.configure(text="选择输出文件夹" if is_folder else "选择导出位置")
        self.recursive_check.configure(state="normal" if is_folder else "disabled")
        self.overwrite_check.configure(state="normal" if is_folder else "disabled")
        self.status_text.set("请选择输入文件夹和输出根目录。" if is_folder else "请选择一个 MP4 文件和导出位置。")

    def _choose_input(self) -> None:
        if self.mode.get() == FOLDER_MODE:
            directory = filedialog.askdirectory(title="选择包含 MP4 的输入文件夹")
            if not directory:
                return
            source = Path(directory)
            self.input_path.set(str(source))
            if not self.output_path.get().strip():
                self.output_path.set(str(source.parent / f"{source.name}_mjpeg"))
            self.status_text.set("已选择输入文件夹，请确认输出根目录。")
            return

        filename = filedialog.askopenfilename(
            title="选择 MP4 文件",
            filetypes=[("MP4 视频", "*.mp4"), ("所有文件", "*.*")],
        )
        if filename:
            source = Path(filename)
            self.input_path.set(str(source))
            if not self.output_path.get().strip():
                self.output_path.set(str(source.with_name(f"{source.stem}.mjpeg")))
            self.status_text.set("已选择输入文件，请确认导出位置。")

    def _choose_output(self) -> None:
        if self.mode.get() == FOLDER_MODE:
            directory = filedialog.askdirectory(title="选择批量转换输出根目录", mustexist=False)
            if directory:
                self.output_path.set(str(Path(directory)))
            return

        source = self._input_file()
        initial_directory = str(source.parent) if source is not None else ""
        initial_file = f"{source.stem}.mjpeg" if source is not None else "output.mjpeg"
        filename = filedialog.asksaveasfilename(
            title="选择 MJPEG 导出位置",
            initialdir=initial_directory,
            initialfile=initial_file,
            defaultextension=".mjpeg",
            filetypes=[("原始 MJPEG 流", "*.mjpeg")],
        )
        if filename:
            selected = Path(filename)
            self.output_path.set(str(selected if selected.suffix.lower() == ".mjpeg" else selected.with_suffix(".mjpeg")))

    def _start_conversion(self) -> None:
        is_folder = self.mode.get() == FOLDER_MODE
        source = self._input_directory() if is_folder else self._input_file()
        if source is None:
            messagebox.showerror(WINDOW_TITLE, "请选择存在的输入文件夹。" if is_folder else "请选择存在的 .mp4 输入文件。")
            return
        destination = self._output_directory() if is_folder else self._output_file()
        if destination is None:
            messagebox.showerror(WINDOW_TITLE, "请选择输出根目录。" if is_folder else "请选择 .mjpeg 导出位置。")
            return
        if not is_folder and source.resolve() == destination.resolve():
            messagebox.showerror(WINDOW_TITLE, "输入文件和导出文件不能相同。")
            return
        if is_folder and destination.exists() and destination.is_file():
            messagebox.showerror(WINDOW_TITLE, "输出根目录不能是普通文件。")
            return
        if not is_folder and destination.exists() and not messagebox.askyesno(WINDOW_TITLE, f"文件已存在，是否覆盖？\n\n{destination}"):
            self.status_text.set("已取消覆盖现有文件。")
            return
        if is_folder and self.overwrite.get() and not messagebox.askyesno(
            WINDOW_TITLE,
            "将覆盖输出根目录中所有同名 .mjpeg 文件。是否继续？",
        ):
            self.status_text.set("已取消批量覆盖。")
            return
        try:
            quality = int(self.quality.get())
        except (ValueError, tk.TclError):
            messagebox.showerror(WINDOW_TITLE, "JPEG 质量必须是 2 到 31 的整数。")
            return
        if not 2 <= quality <= 31:
            messagebox.showerror(WINDOW_TITLE, "JPEG 质量必须在 2 到 31 之间。")
            return

        options = build_options(
            self.mode.get(),
            source,
            destination,
            self.recursive.get() if is_folder else False,
            self.overwrite.get() if is_folder else True,
            quality,
        )
        self.cancel_event = threading.Event()
        self.batch_progress.reset()
        self.progress.stop()
        self.progress.configure(mode="determinate")
        self.progress_value.set(0)
        self.status_text.set("正在准备转换工具…")
        self._append_log(f"输入：{source}\n输出：{destination}\n模式：{'文件夹批量' if is_folder else '单个文件'}")
        self._set_busy(True)
        self.worker = threading.Thread(
            target=self._run_conversion,
            args=(options, self.cancel_event),
            name="mjpeg-conversion-worker",
            daemon=True,
        )
        self.worker.start()

    def _run_conversion(self, options: ConversionOptions, cancel_event: threading.Event) -> None:
        try:
            tools = locate_tools()
            self.events.put(GuiEvent("status", "正在扫描 MP4 文件…"))
            summary = convert_all(
                options=options,
                tools=tools,
                report=lambda message: self.events.put(GuiEvent("log", message)),
                on_progress=lambda source, fraction, state: self.events.put(GuiEvent("progress", (source, fraction, state))),
                cancel_event=cancel_event,
                on_batch_started=lambda total: self.events.put(GuiEvent("batch_started", total)),
                on_item_result=lambda result: self.events.put(GuiEvent("item_result", result)),
            )
            self.events.put(GuiEvent("finished", summary))
        except (FfmpegUnavailableError, ValueError) as error:
            self.events.put(GuiEvent("fatal", str(error)))
        except Exception as error:
            self.events.put(GuiEvent("fatal", f"发生未预期错误：{error}"))

    def _cancel_conversion(self) -> None:
        if self.cancel_event is not None:
            self.cancel_event.set()
            self.status_text.set("正在取消，完成文件将被保留…")
            self.cancel_button.configure(state="disabled")

    def _drain_events(self) -> None:
        try:
            while True:
                self._handle_event(self.events.get_nowait())
        except queue.Empty:
            pass
        self.root.after(100, self._drain_events)

    def _handle_event(self, event: GuiEvent) -> None:
        if event.kind == "log":
            self._append_log(str(event.payload))
        elif event.kind == "status":
            self.status_text.set(str(event.payload))
        elif event.kind == "batch_started":
            self.batch_progress.total = int(event.payload)
            self.status_text.set(f"已发现 {self.batch_progress.total} 个 MP4，正在转换…")
        elif event.kind == "progress":
            source, fraction, state = event.payload  # type: ignore[misc]
            self.batch_progress.active_source = source
            self.batch_progress.active_fraction = fraction
            if fraction is None:
                self.status_text.set(f"正在转换 {self.batch_progress.completed + 1}/{self.batch_progress.total}：{source.name}（时长未知）")
            else:
                self.progress_value.set(self.batch_progress.overall_percent())
                self.status_text.set(
                    f"正在转换 {self.batch_progress.completed + 1}/{self.batch_progress.total}：{source.name}（{int(float(fraction) * 100)}%）"
                )
                if state == "completed":
                    self.progress_value.set(self.batch_progress.overall_percent())
        elif event.kind == "item_result":
            result = event.payload  # type: ignore[assignment]
            self.batch_progress.record_result(result)
            self.progress_value.set(self.batch_progress.overall_percent())
            self._append_item_result(result)
        elif event.kind == "finished":
            self._handle_summary(event.payload)  # type: ignore[arg-type]
        elif event.kind == "fatal":
            self._set_busy(False)
            self.status_text.set("转换无法启动。")
            self._append_log(str(event.payload))
            messagebox.showerror(WINDOW_TITLE, str(event.payload))

    def _handle_summary(self, summary: ConversionSummary) -> None:
        self._set_busy(False)
        cancelled = self.cancel_event is not None and self.cancel_event.is_set()
        self.progress.stop()
        self.progress.configure(mode="determinate")
        self.progress_value.set(100 if not cancelled and self.batch_progress.total else self.batch_progress.overall_percent())
        details = f"成功 {summary.succeeded}，跳过 {summary.skipped}，失败 {summary.failed}"
        if cancelled:
            details += f"，取消 {self.batch_progress.cancelled}；已处理 {len(summary.results)}/{self.batch_progress.total}"
            self.status_text.set(f"已取消转换：{details}。")
            self._append_log(f"批量已取消：{details}")
            messagebox.showinfo(WINDOW_TITLE, f"已取消转换。\n\n{details}\n\n已完成文件已保留，当前半成品已清理。")
        elif summary.failed:
            self.status_text.set(f"批量完成但有失败：{details}。")
            self._append_log(f"批量完成但有失败：{details}")
            messagebox.showwarning(WINDOW_TITLE, f"转换完成，但有文件失败。\n\n{details}\n\n详情见日志。")
        else:
            self.status_text.set(f"转换完成：{details}。")
            self._append_log(f"转换完成：{details}")
            if self.mode.get() == SINGLE_MODE and summary.results and summary.results[0].raw_mjpeg_info is not None:
                result = summary.results[0]
                frames = result.raw_mjpeg_info.frame_count
                messagebox.showinfo(WINDOW_TITLE, f"转换成功。\n\n{result.output}\n\n{frames} 帧，360×360 裸 MJPEG。")
            else:
                messagebox.showinfo(WINDOW_TITLE, f"批量转换完成。\n\n{details}\n\n输出根目录：{self.output_path.get()}")

    def _append_item_result(self, result: ConversionResult) -> None:
        if result.status == "success":
            frames = result.raw_mjpeg_info.frame_count if result.raw_mjpeg_info else 0
            self._append_log(f"成功：{result.source.name} -> {result.output}（{frames} 帧）")
        elif result.status == "skipped":
            self._append_log(f"跳过：{result.source.name} - {result.message}")
        elif result.status == "cancelled":
            self._append_log(f"取消：{result.source.name} - {result.message}")
        else:
            self._append_log(f"失败：{result.source.name} - {result.message}")

    def _input_file(self) -> Path | None:
        value = self.input_path.get().strip()
        if not value:
            return None
        path = Path(value).expanduser()
        return path if path.is_file() and path.suffix.lower() == ".mp4" else None

    def _input_directory(self) -> Path | None:
        value = self.input_path.get().strip()
        if not value:
            return None
        path = Path(value).expanduser()
        return path if path.is_dir() else None

    def _output_file(self) -> Path | None:
        value = self.output_path.get().strip()
        if not value:
            return None
        path = Path(value).expanduser()
        return path if path.suffix.lower() == ".mjpeg" else None

    def _output_directory(self) -> Path | None:
        value = self.output_path.get().strip()
        if not value:
            return None
        path = Path(value).expanduser()
        return path if not path.exists() or path.is_dir() else None

    def _set_busy(self, busy: bool) -> None:
        normal_state = "disabled" if busy else "normal"
        for widget in (
            self.single_radio,
            self.folder_radio,
            self.input_button,
            self.output_button,
            self.input_entry,
            self.output_entry,
            self.quality_spinbox,
            self.start_button,
        ):
            widget.configure(state=normal_state)
        if busy:
            self.recursive_check.configure(state="disabled")
            self.overwrite_check.configure(state="disabled")
        else:
            self._change_mode()
        self.cancel_button.configure(state="normal" if busy else "disabled")

    def _append_log(self, message: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", f"{message}\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _on_close(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            if not messagebox.askyesno(WINDOW_TITLE, "转换仍在进行，是否取消并退出？"):
                return
            self._cancel_conversion()
            self.root.after(200, self._wait_for_worker_then_close)
            return
        self.root.destroy()

    def _wait_for_worker_then_close(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            self.root.after(200, self._wait_for_worker_then_close)
        else:
            self.root.destroy()


def main() -> None:
    root = tk.Tk()
    MjpegApplication(root)
    root.mainloop()


if __name__ == "__main__":
    main()
