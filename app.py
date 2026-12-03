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
VERSION = "1.2.0"
VIDEO_EXT = core.VIDEO_EXT
MARKS = {"wait": "", "run": "⏳ ", "ok": "✔ ", "skip": "⏭ ", "fail": "✘ "}
BOX_W, BOX_H = 460, 340           # 预览框；画面按原比例缩放居中显示（横屏、竖屏都不变形）
FPS_CHOICES = {"每秒 1 帧（推荐）": 1.0, "每 2 秒 1 帧（更快）": 0.5, "每秒 2 帧（更准）": 2.0}
PERF_CHOICES = {"不卡顿（推荐）": 1, "均衡": 2, "最快（较占 CPU）": 4}
SOURCE_TEXT = {"auto": "自动检测", "manual": "手动框选", "default": "默认位置"}

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    BaseTk = TkinterDnD.Tk
except Exception:  # noqa: BLE001
    DND_FILES, BaseTk = None, tk.Tk


class App(BaseTk):
    def __init__(self, initial_files):
        super().__init__()
        self.title(f"{APP_NAME} v{VERSION}")
        self.minsize(980, 760)
        self.geometry("1080x800")
        self.files = []
        self.names = []                 # 列表里显示的名字（文件夹里的视频显示相对路径）
        self.regions = {}               # 视频路径 -> (起, 止, 来源 auto/manual/default)
        self.detecting = set()          # 正在自动检测的视频
        self.preview_frame = None       # 当前预览的原始帧（numpy）
        self.preview_img = None         # 防止 PhotoImage 被回收
        self.img_box = (0, 0, BOX_W, BOX_H)   # 画面在预览框里的位置 (x, y, 宽, 高)
        self.q = queue.Queue()
        self.worker = None
        self.stop_flag = threading.Event()
        self.drag_y0 = None

        self.top_var = tk.DoubleVar(value=75)
        self.bot_var = tk.DoubleVar(value=100)
        self.fps_var = tk.StringVar(value=list(FPS_CHOICES)[0])
        self.perf_var = tk.StringVar(value=list(PERF_CHOICES)[0])
        self.recursive_var = tk.BooleanVar(value=True)
        self.skip_var = tk.BooleanVar(value=True)
        self.auto_var = tk.BooleanVar(value=True)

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
        left = ttk.LabelFrame(root, text=" 视频列表（可直接把视频或文件夹拖进窗口） ", padding=8)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.listbox = tk.Listbox(left, activestyle="none", selectmode="extended",
                                  borderwidth=1, relief="solid", highlightthickness=0)
        self.listbox.grid(row=0, column=0, sticky="nsew")
        self.listbox.bind("<<ListboxSelect>>", lambda e: self._on_select())
        btns = ttk.Frame(left)
        btns.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(btns, text="添加视频…", command=self._pick_files).pack(side="left")
        ttk.Button(btns, text="添加文件夹…", command=self._pick_folder).pack(side="left", padx=6)
        ttk.Button(btns, text="清空", command=self._clear).pack(side="right")
        ttk.Button(btns, text="移除选中", command=self._remove_selected).pack(side="right", padx=6)
        opts = ttk.Frame(left)
        opts.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        ttk.Checkbutton(opts, text="包含子文件夹", variable=self.recursive_var).pack(side="left")
        ttk.Checkbutton(opts, text="跳过已有字幕的视频", variable=self.skip_var).pack(side="left", padx=12)
        self.count_label = ttk.Label(opts, foreground="#666")
        self.count_label.pack(side="right")

        # 右：预览 + 参数
        right = ttk.LabelFrame(root, text=" 字幕区域（在画面上拖动框选） ", padding=8)
        right.grid(row=0, column=1, sticky="n")
        self.canvas = tk.Canvas(right, width=BOX_W, height=BOX_H, bg="#202020",
                                highlightthickness=0, cursor="crosshair")
        self.canvas.grid(row=0, column=0, columnspan=4)
        self.canvas.bind("<ButtonPress-1>", self._drag_start)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._drag_end)

        auto_row = ttk.Frame(right)
        auto_row.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        ttk.Checkbutton(auto_row, text="自动检测字幕位置（每个视频单独检测）",
                        variable=self.auto_var, command=self._on_select).pack(side="left")
        ttk.Button(auto_row, text="应用到全部", command=self._apply_all).pack(side="right")
        ttk.Button(auto_row, text="重新检测", command=self._redetect).pack(side="right", padx=6)

        ttk.Label(right, text="从").grid(row=2, column=0, sticky="e", pady=(6, 0))
        ttk.Scale(right, from_=0, to=99, variable=self.top_var, length=180,
                  command=lambda v: self._slider_changed("top")).grid(row=2, column=1, pady=(6, 0))
        ttk.Label(right, text="到").grid(row=3, column=0, sticky="e")
        ttk.Scale(right, from_=1, to=100, variable=self.bot_var, length=180,
                  command=lambda v: self._slider_changed("bot")).grid(row=3, column=1)
        self.region_label = ttk.Label(right, width=24)
        self.region_label.grid(row=2, column=2, rowspan=2, columnspan=2, sticky="w", padx=8)

        ttk.Label(right, text="抽帧频率").grid(row=4, column=0, sticky="e", pady=(8, 0))
        ttk.Combobox(right, textvariable=self.fps_var, values=list(FPS_CHOICES), state="readonly",
                     width=20).grid(row=4, column=1, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Label(right, text="性能模式").grid(row=5, column=0, sticky="e", pady=(6, 0))
        ttk.Combobox(right, textvariable=self.perf_var, values=list(PERF_CHOICES), state="readonly",
                     width=20).grid(row=5, column=1, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(right, text="输出：视频同目录下的同名 .srt（带时间轴）和 .txt（纯文本）",
                  foreground="#666").grid(row=6, column=0, columnspan=4, sticky="w", pady=(8, 0))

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
        self.log = tk.Text(log_frame, height=8, wrap="word", borderwidth=1, relief="solid",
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
                videos = core.find_videos(p, self.recursive_var.get())
                if not videos:
                    self._log(f"文件夹里没有找到视频：{p}", "err")
                for v in videos:
                    added += self._add_one(v, os.path.relpath(v, p))
            else:
                added += self._add_one(p)
        if added and not self.listbox.curselection():
            self.listbox.selection_set(len(self.files) - added)
            self._on_select()
        self._update_count()

    def _add_one(self, p, name=None):
        p = os.path.abspath(p)
        if not os.path.isfile(p) or p in self.files:
            return 0
        self.files.append(p)
        self.names.append(name or os.path.basename(p))
        self.listbox.insert("end", self.names[-1])
        return 1

    def _pick_folder(self):
        folder = filedialog.askdirectory(title="选择包含视频的文件夹")
        if folder:
            self.add_files([folder])

    def _set_mark(self, i, mark):
        if i >= len(self.files):
            return
        selected = i in self.listbox.curselection()
        self.listbox.delete(i)
        self.listbox.insert(i, MARKS[mark] + self.names[i])
        colors = {"ok": "#2e7d32", "fail": "#c62828", "skip": "#888", "run": "#0a6ebd"}
        self.listbox.itemconfig(i, foreground=colors.get(mark, ""))
        if selected:
            self.listbox.selection_set(i)
        if mark == "run":
            self.listbox.see(i)

    def _update_count(self):
        n = len(self.files)
        done = sum(1 for f in self.files if core.has_subtitle(f))
        self.count_label.config(text=f"共 {n} 个，{done} 个已有字幕" if n else "")

    def _pick_files(self):
        paths = filedialog.askopenfilenames(
            title="选择视频",
            filetypes=[("视频文件", " ".join("*" + e for e in VIDEO_EXT)), ("所有文件", "*.*")])
        self.add_files(paths)

    def _remove_selected(self):
        if self.worker and self.worker.is_alive():
            return
        for i in reversed(self.listbox.curselection()):
            self.listbox.delete(i)
            self.regions.pop(self.files[i], None)
            del self.files[i]
            del self.names[i]
        self.preview_frame = None
        self._draw_preview()
        self._update_count()

    def _clear(self):
        if self.worker and self.worker.is_alive():
            return
        self.listbox.delete(0, "end")
        self.files.clear()
        self.names.clear()
        self.regions.clear()
        self.preview_frame = None
        self._draw_preview()
        self._update_count()

    def _selected_paths(self):
        return [self.files[i] for i in self.listbox.curselection() if i < len(self.files)]

    def _current(self):
        sel = self._selected_paths()
        return sel[0] if sel else None

    def _on_select(self):
        path = self._current()
        if not path:
            return
        try:
            self.preview_frame = core.read_preview_frame(path)
        except Exception:  # noqa: BLE001
            self.preview_frame = None
        if path not in self.regions and self.auto_var.get():
            self._start_detect(path)
        self._show_region_of(path)

    # ------------------------------------------------------------ 字幕区域
    def _start_detect(self, path):
        if path in self.detecting:
            return
        self.detecting.add(path)
        threads = PERF_CHOICES[self.perf_var.get()]

        def job():
            try:
                r = core.detect_region(path, threads=threads)
                result = (r[0], r[1], "auto") if r else (*core.default_region(path), "default")
            except Exception:  # noqa: BLE001
                result = None
            self.q.put(("region", path, result))
        threading.Thread(target=job, daemon=True).start()

    def _redetect(self):
        for path in self._selected_paths():
            self.regions.pop(path, None)
            self._start_detect(path)
        self._show_region_of(self._current())

    def _apply_all(self):
        top, bot = self._region()
        for path in self.files:
            self.regions[path] = (top, bot, "manual")
        self._update_region_label()
        self._log(f"已把字幕区域 {top:.0%} ~ {bot:.0%} 应用到全部 {len(self.files)} 个视频。", "info")

    def _show_region_of(self, path):
        """把滑块和预览切换到某个视频的字幕区域。"""
        if path in self.regions:
            top, bot, _ = self.regions[path]
            self.top_var.set(round(top * 100))
            self.bot_var.set(round(bot * 100))
        self._update_region_label()
        self._draw_preview()

    def _region(self):
        return self.top_var.get() / 100, self.bot_var.get() / 100

    def _set_manual(self):
        top, bot = self._region()
        for path in self._selected_paths():
            self.regions[path] = (top, bot, "manual")
            self.detecting.discard(path)          # 手动优先，晚到的检测结果不再覆盖
        self._update_region_label()
        self._draw_preview()

    def _slider_changed(self, which):
        top, bot = self.top_var.get(), self.bot_var.get()
        if bot - top < 1:
            if which == "top":
                self.bot_var.set(min(100, top + 1))
            else:
                self.top_var.set(max(0, bot - 1))
        self._set_manual()

    def _update_region_label(self):
        path = self._current()
        if path in self.detecting and path not in self.regions:
            src = "检测中…"
        elif path in self.regions:
            src = SOURCE_TEXT[self.regions[path][2]]
        else:
            src = "自动检测" if self.auto_var.get() else "手动框选"
        self.region_label.config(
            text=f"画面高度 {self.top_var.get():.0f}% ~ {self.bot_var.get():.0f}%\n（{src}）")

    def _canvas_to_ratio(self, y):
        x0, y0, w, h = self.img_box
        return min(1.0, max(0.0, (y - y0) / h))

    def _drag_start(self, e):
        self.drag_y0 = e.y

    def _drag_move(self, e):
        if self.drag_y0 is None:
            return
        r0, r1 = sorted((self._canvas_to_ratio(self.drag_y0), self._canvas_to_ratio(e.y)))
        if (r1 - r0) * self.img_box[3] < 3:
            return
        self.top_var.set(round(r0 * 100))
        self.bot_var.set(max(round(r1 * 100), self.top_var.get() + 1))
        self._set_manual()

    def _drag_end(self, e):
        self._drag_move(e)
        self.drag_y0 = None

    def _draw_preview(self):
        self.canvas.delete("all")
        top, bot = self._region()
        if self.preview_frame is not None:
            import cv2
            import numpy as np
            fh, fw = self.preview_frame.shape[:2]
            s = min(BOX_W / fw, BOX_H / fh)
            w, h = max(1, int(fw * s)), max(1, int(fh * s))
            x0, y0 = (BOX_W - w) // 2, (BOX_H - h) // 2
            self.img_box = (x0, y0, w, h)
            img = cv2.resize(self.preview_frame, (w, h), interpolation=cv2.INTER_AREA)
            a, b = int(top * h), int(bot * h)
            dim = (img * 0.35).astype(np.uint8)
            dim[a:b] = img[a:b]
            ok, buf = cv2.imencode(".png", dim)
            self.preview_img = tk.PhotoImage(data=base64.b64encode(buf.tobytes()))
            self.canvas.create_image(x0, y0, image=self.preview_img, anchor="nw")
            self.canvas.create_rectangle(x0 + 1, y0 + a, x0 + w - 1, y0 + b, outline="#ff4d4f", width=2)
            if self._current() in self.detecting and self._current() not in self.regions:
                self.canvas.create_text(BOX_W // 2, 16, text="正在自动检测字幕位置…", fill="#ffd666")
        else:
            self.img_box = (0, 0, BOX_W, BOX_H)
            self.canvas.create_text(BOX_W // 2, BOX_H // 2, fill="#888",
                                    text="选中一个视频后在这里预览\n会自动检测字幕位置，也可以拖动鼠标框选",
                                    justify="center")

    # ------------------------------------------------------------ 任务
    def _start(self):
        if not self.files:
            messagebox.showinfo(APP_NAME, "请先添加视频（可以直接把视频拖进窗口）。")
            return
        self.stop_flag.clear()
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self._log_clear()
        for i in range(len(self.files)):
            self._set_mark(i, "wait")
        args = (list(self.files), dict(self.regions), self.auto_var.get(), self._region(),
                FPS_CHOICES[self.fps_var.get()], PERF_CHOICES[self.perf_var.get()], self.skip_var.get())
        self.worker = threading.Thread(target=self._run, args=args, daemon=True)
        self.worker.start()

    def _stop(self):
        self.stop_flag.set()
        self.stop_btn.config(state="disabled")
        self.status.config(text="正在取消…")

    def _run(self, files, regions, auto, fallback, fps, threads, skip_existing):
        q = self.q
        n = len(files)
        ok_count = skip_count = fail_count = 0
        for i, path in enumerate(files):
            if self.stop_flag.is_set():
                break
            name = os.path.basename(path)
            if skip_existing and core.has_subtitle(path):
                skip_count += 1
                q.put(("item", i, "skip"))
                q.put(("log", f"⏭ [{i + 1}/{n}] 已有字幕，跳过：{name}", None))
                continue
            q.put(("item", i, "run"))
            q.put(("log", f"\n▶ [{i + 1}/{n}] {name}", "info"))
            q.put(("status", f"[{i + 1}/{n}] 准备中…"))

            def progress(pct, text, i=i):
                q.put(("progress", pct, f"[{i + 1}/{n}] {pct:.0f}%"))
                if text:
                    q.put(("log", text, None))

            log = lambda s: q.put(("log", s, "info"))  # noqa: E731
            try:
                if path in regions:
                    top, bot, src = regions[path]
                    region = (top, bot)
                    log(f"字幕位置（{SOURCE_TEXT[src]}）：画面高度 {top:.0%} ~ {bot:.0%}")
                elif auto:
                    q.put(("status", f"[{i + 1}/{n}] 检测字幕位置…"))
                    region = core.resolve_region(path, threads, log=log, should_stop=self.stop_flag.is_set)
                    q.put(("region", path, (*region, "auto")))
                else:
                    region = fallback
                    log(f"字幕位置（手动框选）：画面高度 {region[0]:.0%} ~ {region[1]:.0%}")
                segs = core.extract_ocr(path, region, fps, threads=threads, progress=progress,
                                        log=log, should_stop=self.stop_flag.is_set)
                if self.stop_flag.is_set():
                    q.put(("item", i, "wait"))
                    break
                srt, txt = core.save_outputs(path, segs)
                ok_count += 1
                q.put(("item", i, "ok"))
                q.put(("log", f"✔ 共 {len(segs)} 条，已保存：\n  {srt}\n  {txt}", "info"))
            except Exception as e:  # noqa: BLE001
                fail_count += 1
                q.put(("item", i, "fail"))
                q.put(("log", f"✘ 失败：{e}", "err"))
        q.put(("done", ok_count, skip_count, fail_count, n))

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
                elif kind == "item":
                    self._set_mark(msg[1], msg[2])
                elif kind == "region":
                    _, path, result = msg
                    was_detecting = path in self.detecting
                    self.detecting.discard(path)
                    manual = self.regions.get(path, (0, 0, ""))[2] == "manual"
                    if result and not manual and (was_detecting or path not in self.regions):
                        self.regions[path] = result
                    if path == self._current():
                        self._show_region_of(path)
                elif kind == "done":
                    _, ok, skipped, failed, total = msg
                    self.start_btn.config(state="normal")
                    self.stop_btn.config(state="disabled")
                    self._update_count()
                    stopped = self.stop_flag.is_set()
                    summary = f"成功 {ok}，跳过 {skipped}，失败 {failed}，共 {total} 个"
                    self.status.config(text="已取消" if stopped else f"完成 {ok + skipped}/{total}")
                    if stopped:
                        self._log(f"\n已取消：{summary}。", "info")
                    else:
                        self.progress["value"] = 100
                        self._log(f"\n全部完成：{summary}。", "info")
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
        # 命令行模式：VideoSubExtractor.exe --cli 视频或文件夹 [--region 0.8,1.0] [--fps 0.5]
        if sys.stdout is None:            # 无控制台的 exe 里 print 会报错
            sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
        sys.argv = [sys.argv[0]] + sys.argv[2:]
        return core.main()
    core.set_low_priority()
    try:  # 高分屏下字体清晰
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass
    # 把视频拖到 exe 图标上打开时，文件路径会作为参数传进来
    App([a for a in sys.argv[1:] if os.path.exists(a)]).mainloop()


if __name__ == "__main__":
    main()
