"""视频硬字幕提取 —— 图形界面。"""
import base64
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import subextract as core

APP_NAME = "视频硬字幕提取"
VERSION = "1.0.0"
VIDEO_EXT = (".mp4", ".mkv", ".avi", ".mov", ".flv", ".wmv", ".webm", ".ts", ".m4v")
PREVIEW_W, PREVIEW_H = 480, 270
FPS_CHOICES = {"每秒 1 帧（推荐）": 1.0, "每 2 秒 1 帧（更快）": 0.5, "每秒 2 帧（更准）": 2.0}

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    BaseTk = TkinterDnD.Tk
except Exception:  # noqa: BLE001
    DND_FILES, BaseTk = None, tk.Tk


class App(BaseTk):
    def __init__(self, initial_files):
        super().__init__()
        self.title(f"{APP_NAME} v{VERSION}")
        self.minsize(900, 600)
        self.files = []
        self.preview_frame = None       # 当前预览的原始帧（numpy）
        self.preview_img = None         # 防止 PhotoImage 被回收
        self.q = queue.Queue()
        self.worker = None
        self.stop_flag = threading.Event()
        self.drag_y0 = None

        self.top_var = tk.DoubleVar(value=75)
        self.bot_var = tk.DoubleVar(value=100)
        self.fps_var = tk.StringVar(value=list(FPS_CHOICES)[0])

        self._build_ui()
        self.add_files(initial_files)
        self.after(100, self._poll)

    # ------------------------------------------------------------ 界面
    def _build_ui(self):
        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        default_font = ("Microsoft YaHei UI", 10)
        self.option_add("*Font", default_font)
        style.configure(".", font=default_font)
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 11, "bold"))

        root = ttk.Frame(self, padding=12)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)
        root.columnconfigure(1, weight=0)
        root.rowconfigure(0, weight=1)
        root.rowconfigure(3, weight=1)

        # 左：文件列表
        left = ttk.LabelFrame(root, text=" 视频列表（可直接把视频拖进窗口） ", padding=8)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.listbox = tk.Listbox(left, activestyle="none", selectmode="extended",
                                  borderwidth=1, relief="solid", highlightthickness=0)
        self.listbox.grid(row=0, column=0, columnspan=3, sticky="nsew")
        self.listbox.bind("<<ListboxSelect>>", lambda e: self._on_select())
        ttk.Button(left, text="添加视频…", command=self._pick_files).grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Button(left, text="移除选中", command=self._remove_selected).grid(row=1, column=1, padx=6, pady=(8, 0))
        ttk.Button(left, text="清空", command=self._clear).grid(row=1, column=2, pady=(8, 0))

        # 右：预览 + 参数
        right = ttk.LabelFrame(root, text=" 字幕区域（在画面上拖动框选） ", padding=8)
        right.grid(row=0, column=1, sticky="n")
        self.canvas = tk.Canvas(right, width=PREVIEW_W, height=PREVIEW_H, bg="#202020",
                                highlightthickness=0, cursor="crosshair")
        self.canvas.grid(row=0, column=0, columnspan=4)
        self.canvas.bind("<ButtonPress-1>", self._drag_start)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._drag_move)

        ttk.Label(right, text="从").grid(row=1, column=0, sticky="e", pady=(8, 0))
        ttk.Scale(right, from_=0, to=99, variable=self.top_var, length=180,
                  command=lambda v: self._region_changed("top")).grid(row=1, column=1, pady=(8, 0))
        ttk.Label(right, text="到").grid(row=2, column=0, sticky="e")
        ttk.Scale(right, from_=1, to=100, variable=self.bot_var, length=180,
                  command=lambda v: self._region_changed("bot")).grid(row=2, column=1)
        self.region_label = ttk.Label(right, width=22)
        self.region_label.grid(row=1, column=2, rowspan=2, columnspan=2, sticky="w", padx=8)

        ttk.Label(right, text="抽帧频率").grid(row=3, column=0, sticky="e", pady=(10, 0))
        ttk.Combobox(right, textvariable=self.fps_var, values=list(FPS_CHOICES), state="readonly",
                     width=20).grid(row=3, column=1, columnspan=3, sticky="w", pady=(10, 0))
        ttk.Label(right, text="输出：视频同目录下的同名 .srt（带时间轴）和 .txt（纯文本）",
                  foreground="#666").grid(row=4, column=0, columnspan=4, sticky="w", pady=(10, 0))

        # 中：按钮 + 进度
        bar = ttk.Frame(root)
        bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(12, 4))
        bar.columnconfigure(2, weight=1)
        self.start_btn = ttk.Button(bar, text="开始提取", style="Accent.TButton", command=self._start)
        self.start_btn.grid(row=0, column=0, ipadx=10, ipady=2)
        self.stop_btn = ttk.Button(bar, text="取消", command=self._stop, state="disabled")
        self.stop_btn.grid(row=0, column=1, padx=8)
        self.progress = ttk.Progressbar(bar, maximum=100)
        self.progress.grid(row=0, column=2, sticky="ew", padx=(8, 8))
        self.status = ttk.Label(bar, text="就绪", width=26)
        self.status.grid(row=0, column=3, sticky="e")

        ttk.Label(root, text="识别结果").grid(row=2, column=0, sticky="w", pady=(6, 2))
        log_frame = ttk.Frame(root)
        log_frame.grid(row=3, column=0, columnspan=2, sticky="nsew")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        self.log = tk.Text(log_frame, height=10, wrap="word", borderwidth=1, relief="solid",
                           state="disabled", font=("Microsoft YaHei UI", 10))
        self.log.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(log_frame, command=self.log.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=sb.set)
        self.log.tag_configure("info", foreground="#0a6ebd")
        self.log.tag_configure("err", foreground="#c62828")

        if DND_FILES:
            self.drop_target_register(DND_FILES)
            self.dnd_bind("<<Drop>>", lambda e: self.add_files(self.tk.splitlist(e.data)))

        self._update_region_label()
        self._draw_preview()

    # ------------------------------------------------------------ 文件
    def add_files(self, paths):
        added = 0
        for p in paths:
            if os.path.isdir(p):
                for name in sorted(os.listdir(p)):
                    if name.lower().endswith(VIDEO_EXT):
                        added += self._add_one(os.path.join(p, name))
            else:
                added += self._add_one(p)
        if added and not self.listbox.curselection():
            self.listbox.selection_set(len(self.files) - added)
            self._on_select()

    def _add_one(self, p):
        p = os.path.abspath(p)
        if not os.path.isfile(p) or p in self.files:
            return 0
        self.files.append(p)
        self.listbox.insert("end", os.path.basename(p))
        return 1

    def _pick_files(self):
        paths = filedialog.askopenfilenames(
            title="选择视频",
            filetypes=[("视频文件", " ".join("*" + e for e in VIDEO_EXT)), ("所有文件", "*.*")])
        self.add_files(paths)

    def _remove_selected(self):
        for i in reversed(self.listbox.curselection()):
            self.listbox.delete(i)
            del self.files[i]
        self.preview_frame = None
        self._draw_preview()

    def _clear(self):
        self.listbox.delete(0, "end")
        self.files.clear()
        self.preview_frame = None
        self._draw_preview()

    def _on_select(self):
        sel = self.listbox.curselection()
        if not sel:
            return
        try:
            self.preview_frame = core.read_preview_frame(self.files[sel[0]])
        except Exception:  # noqa: BLE001
            self.preview_frame = None
        self._draw_preview()

    # ------------------------------------------------------------ 字幕区域
    def _region(self):
        return self.top_var.get() / 100, self.bot_var.get() / 100

    def _region_changed(self, which):
        top, bot = self.top_var.get(), self.bot_var.get()
        if bot - top < 1:
            if which == "top":
                self.bot_var.set(min(100, top + 1))
            else:
                self.top_var.set(max(0, bot - 1))
        self._update_region_label()
        self._draw_preview()

    def _update_region_label(self):
        self.region_label.config(
            text=f"画面高度 {self.top_var.get():.0f}% ~ {self.bot_var.get():.0f}%")

    def _drag_start(self, e):
        self.drag_y0 = e.y

    def _drag_move(self, e):
        if self.drag_y0 is None:
            return
        y0, y1 = sorted((self.drag_y0, e.y))
        y0, y1 = max(0, y0), min(PREVIEW_H, y1)
        if y1 - y0 < 3:
            return
        self.top_var.set(round(y0 * 100 / PREVIEW_H))
        self.bot_var.set(max(round(y1 * 100 / PREVIEW_H), self.top_var.get() + 1))
        self._update_region_label()
        self._draw_preview()

    def _draw_preview(self):
        self.canvas.delete("all")
        top, bot = self._region()
        y0, y1 = int(top * PREVIEW_H), int(bot * PREVIEW_H)
        if self.preview_frame is not None:
            import cv2
            import numpy as np
            img = cv2.resize(self.preview_frame, (PREVIEW_W, PREVIEW_H), interpolation=cv2.INTER_AREA)
            dim = (img * 0.35).astype(np.uint8)
            dim[y0:y1] = img[y0:y1]
            ok, buf = cv2.imencode(".png", dim)
            self.preview_img = tk.PhotoImage(data=base64.b64encode(buf.tobytes()))
            self.canvas.create_image(0, 0, image=self.preview_img, anchor="nw")
        else:
            self.canvas.create_text(PREVIEW_W // 2, PREVIEW_H // 2, fill="#888",
                                    text="选中一个视频后在这里预览\n拖动鼠标框选字幕所在的区域",
                                    justify="center")
        self.canvas.create_rectangle(1, y0, PREVIEW_W - 1, y1, outline="#ff4d4f", width=2)

    # ------------------------------------------------------------ 任务
    def _start(self):
        if not self.files:
            messagebox.showinfo(APP_NAME, "请先添加视频（可以直接把视频拖进窗口）。")
            return
        self.stop_flag.clear()
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self._log_clear()
        args = (list(self.files), self._region(), FPS_CHOICES[self.fps_var.get()])
        self.worker = threading.Thread(target=self._run, args=args, daemon=True)
        self.worker.start()

    def _stop(self):
        self.stop_flag.set()
        self.stop_btn.config(state="disabled")
        self.status.config(text="正在取消…")

    def _run(self, files, region, fps):
        q = self.q
        n = len(files)
        ok_count = 0
        for i, path in enumerate(files):
            if self.stop_flag.is_set():
                break
            name = os.path.basename(path)
            q.put(("log", f"\n▶ [{i + 1}/{n}] {name}", "info"))
            q.put(("status", f"[{i + 1}/{n}] 加载中…"))

            def progress(pct, text, i=i):
                q.put(("progress", pct, f"[{i + 1}/{n}] {pct:.0f}%"))
                if text:
                    q.put(("log", text, None))

            try:
                segs = core.extract_ocr(path, region, fps, progress=progress,
                                        log=lambda s: q.put(("log", s, "info")),
                                        should_stop=self.stop_flag.is_set)
                if self.stop_flag.is_set():
                    break
                srt, txt = core.save_outputs(path, segs)
                ok_count += 1
                q.put(("log", f"✔ 共 {len(segs)} 条，已保存：\n  {srt}\n  {txt}", "info"))
            except Exception as e:  # noqa: BLE001
                q.put(("log", f"✘ 失败：{e}", "err"))
        q.put(("done", ok_count, n))

    def _poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self._log(msg[1], msg[2])
                elif kind == "progress":
                    self.progress["value"] = msg[1]
                    self.status.config(text=msg[2])
                elif kind == "status":
                    self.progress["value"] = 0
                    self.status.config(text=msg[1])
                elif kind == "done":
                    self.start_btn.config(state="normal")
                    self.stop_btn.config(state="disabled")
                    stopped = self.stop_flag.is_set()
                    self.status.config(text="已取消" if stopped else f"完成 {msg[1]}/{msg[2]}")
                    if not stopped:
                        self.progress["value"] = 100
                        self._log(f"\n全部完成：成功 {msg[1]} 个，共 {msg[2]} 个。", "info")
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _log(self, text, tag=None):
        self.log.config(state="normal")
        self.log.insert("end", text + "\n", tag or ())
        self.log.see("end")
        self.log.config(state="disabled")

    def _log_clear(self):
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        # 命令行模式：VideoSubExtractor.exe --cli 视频.mp4 [--region 0.8,1.0] [--fps 0.5]
        if sys.stdout is None:            # 无控制台的 exe 里 print 会报错
            sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
        sys.argv = [sys.argv[0]] + sys.argv[2:]
        return core.main()
    try:  # 高分屏下字体清晰
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass
    # 把视频拖到 exe 图标上打开时，文件路径会作为参数传进来
    App([a for a in sys.argv[1:] if os.path.exists(a)]).mainloop()


if __name__ == "__main__":
    main()
