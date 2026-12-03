"""
轻量视频硬字幕提取核心（画面 OCR）。图形界面见 app.py。

省算力策略：
  1. 只裁剪字幕所在区域（默认画面下方 25%）
  2. 每秒只抽 1 帧（可调）
  3. 字幕区域画面没变化就直接复用上一次结果，不重复 OCR
  4. 用 RapidOCR（PP-OCR 移动端模型 + ONNX），纯 CPU 即可

命令行用法：
  python subextract.py 视频.mp4                       # 输出 视频.srt 和 视频.txt
  python subextract.py 视频.mp4 --region 0.8,1.0 --fps 0.5
"""
import argparse
import difflib
import os
import sys
import time

VIDEO_EXT = (".mp4", ".mkv", ".avi", ".mov", ".flv", ".wmv", ".webm", ".ts", ".m4v")
_ENGINES = {}


def find_videos(path, recursive=True):
    """路径是文件就返回它；是文件夹就找出其中的视频（可含子文件夹），按路径排序。"""
    if os.path.isfile(path):
        return [os.path.abspath(path)]
    found = []
    if os.path.isdir(path):
        if recursive:
            for root, dirs, files in os.walk(path):
                dirs.sort()
                found += [os.path.join(root, f) for f in sorted(files) if f.lower().endswith(VIDEO_EXT)]
        else:
            found = [os.path.join(path, f) for f in sorted(os.listdir(path))
                     if f.lower().endswith(VIDEO_EXT) and os.path.isfile(os.path.join(path, f))]
    return [os.path.abspath(f) for f in found]


def has_subtitle(video):
    return os.path.isfile(os.path.splitext(video)[0] + ".srt")


def get_engine(threads=1, max_width=960):
    """RapidOCR 引擎按线程数缓存，只加载一次。"""
    if threads not in _ENGINES:
        from rapidocr_onnxruntime import RapidOCR
        # 1) 默认会把短边放大到 736，宽扁的字幕条会被放大成巨图，慢 10 倍以上；
        #    改为长边不超过 960 且不放大；字幕都是横排，关掉方向分类。
        # 2) 默认线程数 = 全部核心，在 20 线程的 CPU 上线程互相抢占，反而更慢且整机卡顿。
        #    实测 1 线程：速度只比 4 线程慢约 20%，CPU 占用却只有 1/7。
        _ENGINES[threads] = RapidOCR(det_limit_type="max", det_limit_side_len=max_width,
                                     use_cls=False, intra_op_num_threads=threads,
                                     inter_op_num_threads=1)
    return _ENGINES[threads]


def set_low_priority():
    """把本进程优先级降为“低于正常”，避免抢占前台程序。"""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            BELOW_NORMAL_PRIORITY_CLASS = 0x4000
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.SetPriorityClass.restype = wintypes.BOOL
            k32.SetPriorityClass(k32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)
        except Exception:  # noqa: BLE001
            pass
    else:
        try:
            os.nice(10)
        except Exception:  # noqa: BLE001
            pass


def open_video(video):
    """优先用显卡硬件解码（不支持时 OpenCV 会自动回落到 CPU），解码线程限制为 2。"""
    import cv2
    cv2.setNumThreads(1)
    params = [cv2.CAP_PROP_HW_ACCELERATION, cv2.VIDEO_ACCELERATION_ANY,
              cv2.CAP_PROP_N_THREADS, 2]
    cap = cv2.VideoCapture(video, cv2.CAP_FFMPEG, params)
    if not cap.isOpened():
        cap = cv2.VideoCapture(video)
    hw = cap.get(cv2.CAP_PROP_HW_ACCELERATION) if cap.isOpened() else 0
    return cap, bool(hw)


# ---------------------------------------------------------------- 输出
def fmt_ts(sec: float) -> str:
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(segments, path):
    with open(path, "w", encoding="utf-8") as f:
        for i, (st, et, text) in enumerate(segments, 1):
            f.write(f"{i}\n{fmt_ts(st)} --> {fmt_ts(et)}\n{text}\n\n")


def write_txt(segments, path):
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(text for _, _, text in segments) + "\n")


def save_outputs(video, segments):
    base = os.path.splitext(video)[0]
    write_srt(segments, base + ".srt")
    write_txt(segments, base + ".txt")
    return base + ".srt", base + ".txt"


def _is_cjk(ch: str) -> bool:
    return ("一" <= ch <= "鿿" or "぀" <= ch <= "ヿ" or "가" <= ch <= "힯"
            or ch in "，。！？、；：“”‘’（）《》…—｜")


def join_pieces(pieces):
    """把多个文字块拼成一句：中文与中文之间不加空格，其余加一个空格。"""
    out = ""
    for s in pieces:
        s = s.strip()
        if not s:
            continue
        if out and not (_is_cjk(out[-1]) and _is_cjk(s[0])):
            out += " "
        out += s
    return out


def similar(a: str, b: str, th: float = 0.8) -> bool:
    if a == b:
        return True
    if not a or not b:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= th


# ---------------------------------------------------------------- 字幕位置
def video_size(video):
    import cv2
    cap = cv2.VideoCapture(video)
    w, h = cap.get(cv2.CAP_PROP_FRAME_WIDTH), cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
    cap.release()
    return int(w), int(h)


def default_region(video):
    """检测不到时的默认区域：横屏取下方 1/4，竖屏取中下部（短视频字幕常见位置）。"""
    w, h = video_size(video)
    return (0.55, 0.85) if h > w else (0.75, 1.0)


def detect_region(video, samples=8, threads=1, should_stop=None):
    """
    自动检测字幕所在的高度区域，返回 (起, 止)（占画面高度的比例），找不到返回 None。

    做法：在视频中均匀抽 samples 帧做整幅文字识别，按高度把文字块聚成若干行带，
    字幕带的特征是：水平居中、多帧都出现、而且内容在变化。
    以此排除固定标题、角落水印、底部作者简介（左对齐）等干扰文字。
    """
    import cv2
    import numpy as np

    engine = get_engine(threads)
    cap = cv2.VideoCapture(video)
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    if not cap.isOpened() or total <= 0:
        return None
    boxes = []                      # (帧序号, 中心y, 上沿, 下沿, 文本)
    for k in range(samples):
        if should_stop and should_stop():
            break
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (0.05 + 0.9 * k / max(1, samples - 1))))
        ok, f = cap.read()
        if not ok:
            continue
        s = 960 / max(f.shape[:2])
        if s < 1:
            f = cv2.resize(f, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        h, w = f.shape[:2]
        result, _ = engine(f)
        for box, text, score in result or []:
            text = text.strip()
            if score < 0.6 or len(text) < 2:
                continue
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            if abs((min(xs) + max(xs)) / 2 / w - 0.5) > 0.15:     # 不居中的不是字幕
                continue
            boxes.append((k, (min(ys) + max(ys)) / 2 / h, min(ys) / h, max(ys) / h, text))
    cap.release()
    if not boxes:
        return None

    boxes.sort(key=lambda b: b[1])
    bands = [[boxes[0]]]
    for b in boxes[1:]:
        if b[1] - bands[-1][-1][1] < 0.05:
            bands[-1].append(b)
        else:
            bands.append([b])

    best, best_key = None, None
    for band in bands:
        frames = {b[0] for b in band}
        texts = {b[4] for b in band}
        if len(frames) < max(3, samples * 0.25) or len(texts) < 3:
            continue                                    # 出现太少或内容不变（固定标题）
        key = (len(texts), np.median([b[1] for b in band]))   # 内容变化最多者；并列取更靠下
        if best_key is None or key > best_key:
            best, best_key = band, key
    if best is None:
        return None

    tops = np.array([b[2] for b in best])
    bots = np.array([b[3] for b in best])
    # 用这一带文字的最上沿/最下沿（多行字幕的第二行只占少数帧，不能当离群值丢掉），再留半行余量
    pad = float(np.median(bots - tops)) * 0.6
    top = max(0.0, float(tops.min()) - pad)
    bot = min(1.0, float(bots.max()) + pad)
    if bot - top < 0.05:
        mid = (top + bot) / 2
        top, bot = max(0.0, mid - 0.025), min(1.0, mid + 0.025)
    return round(top, 3), round(bot, 3)


def resolve_region(video, threads=1, log=print, should_stop=None):
    """自动检测字幕区域；检测不到时按横竖屏使用默认区域。"""
    region = detect_region(video, threads=threads, should_stop=should_stop)
    if region:
        log(f"自动检测字幕位置：画面高度 {region[0]:.0%} ~ {region[1]:.0%}")
        return region
    region = default_region(video)
    log(f"未检测到明显的字幕，使用默认区域：画面高度 {region[0]:.0%} ~ {region[1]:.0%}")
    return region


# ---------------------------------------------------------------- 预览
def read_preview_frame(video, at=0.3):
    """取视频某个位置（比例）的一帧，用于界面预览字幕区域。"""
    import cv2
    cap = cv2.VideoCapture(video)
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    if total > 0:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * at))
    ok, frame = cap.read()
    cap.release()
    return frame if ok else None


# ---------------------------------------------------------------- OCR
def extract_ocr(video, region=(0.75, 1.0), sample_fps=1.0, diff_th=6.0,
                min_score=0.6, min_dur=0.3, max_width=960, threads=1,
                progress=None, log=print, should_stop=None):
    """
    progress(百分比 0-100, 已识别文本或 None)
    log(字符串)
    should_stop() -> True 时提前结束
    """
    import cv2
    import numpy as np

    engine = get_engine(threads, max_width)
    cap, hw = open_video(video)
    if not cap.isOpened():
        raise RuntimeError(f"无法打开视频：{video}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, int(round(fps / sample_fps)))
    log(f"帧率 {fps:.2f}，时长 {total / fps / 60:.1f} 分钟，每 {step} 帧取 1 帧，"
        f"{'显卡' if hw else 'CPU'}解码，识别线程 {threads}")

    raw = []            # [(时间, 文本)]
    last_gray = None
    last_text = ""
    ocr_calls = 0
    idx = 0
    t0 = time.time()
    while True:
        if should_stop and should_stop():
            log("已取消")
            break
        # grab() 只解码不转换，跳帧时更省
        if not cap.grab():
            break
        if idx % step:
            idx += 1
            continue
        ok, frame = cap.retrieve()
        if not ok:
            break
        t = idx / fps
        h = frame.shape[0]
        crop = frame[int(h * region[0]):int(h * region[1]), :]
        if crop.shape[1] > max_width:
            scale = max_width / crop.shape[1]
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)

        new_text = None
        if last_gray is not None and float(np.mean(cv2.absdiff(gray, last_gray))) < diff_th:
            text = last_text                      # 画面没变，复用
        else:
            result, _ = engine(crop)
            ocr_calls += 1
            if result:
                # 按行（从上到下）、行内从左到右排序后拼接；多行字幕拼成一句
                result.sort(key=lambda r: (round(r[0][0][1] / 20), r[0][0][0]))
                text = join_pieces(r[1] for r in result if r[2] >= min_score)
            else:
                text = ""
            if text and not similar(text, last_text):
                new_text = text
            last_gray, last_text = gray, text
        raw.append((t, text))
        idx += 1
        if progress and total:
            progress(min(100.0, idx * 100 / total), new_text)
    cap.release()
    log(f"抽帧 {len(raw)}，实际识别 {ocr_calls} 次，用时 {time.time() - t0:.1f} 秒")

    return merge_samples(raw, step / fps, min_dur)


def merge_samples(raw, interval, min_dur=0.3):
    """
    把逐帧识别结果合并成字幕条。
    1) 连续完全相同的文本合成一段；
    2) 只出现 1 帧、且与相邻段相似的文本视为识别误差，并入相邻段。
       连续多帧都稳定的文本即使只差一个字（如“第1集”“第2集”）也保留为独立字幕。
    """
    runs = []                                   # [开始, 结束, 文本, 帧数]
    for t, text in raw:
        if runs and runs[-1][2] == text:
            runs[-1][1] = t + interval
            runs[-1][3] += 1
        else:
            runs.append([t, t + interval, text, 1])

    segs = []
    for r in runs:
        prev = segs[-1] if segs else None
        if prev and prev[2] and r[2] and (prev[3] == 1 or r[3] == 1) and similar(prev[2], r[2], 0.6):
            if r[3] > prev[3] or (r[3] == prev[3] and len(r[2]) > len(prev[2])):
                prev[2] = r[2]                  # 保留出现更多次 / 更完整的版本
            prev[1] = r[1]
            prev[3] += r[3]
        else:
            segs.append(list(r))
    return [(s, e, txt) for s, e, txt, _ in segs if txt and e - s >= min_dur]


# ---------------------------------------------------------------- 命令行
def main():
    p = argparse.ArgumentParser(description="轻量视频硬字幕提取（画面 OCR）")
    p.add_argument("video", nargs="+", help="视频文件或文件夹（可多个）")
    p.add_argument("--no-recursive", action="store_true", help="文件夹不包含子文件夹")
    p.add_argument("--redo", action="store_true", help="已有同名 .srt 的视频也重新提取（默认跳过）")
    p.add_argument("--region", default="auto",
                   help="字幕区域，画面高度的比例 起,止，如 0.8,1.0；默认 auto 为每个视频自动检测")
    p.add_argument("--fps", type=float, default=1.0,
                   help="每秒抽帧数（默认 1；0.5 = 每 2 秒一帧）")
    p.add_argument("--threads", type=int, default=1,
                   help="识别线程数（默认 1，最不卡；4 约快 20%%，但 CPU 占用高很多）")
    a = p.parse_args()

    set_low_priority()
    fixed = None if a.region == "auto" else tuple(float(x) for x in a.region.split(","))
    videos = []
    for path in a.video:
        found = find_videos(path, not a.no_recursive)
        if not found:
            print(f"找不到视频：{path}")
        videos += [v for v in found if v not in videos]
    done = skipped = failed = 0
    for i, v in enumerate(videos, 1):
        if not a.redo and has_subtitle(v):
            print(f"\n[{i}/{len(videos)}] 跳过（已有字幕）：{v}")
            skipped += 1
            continue
        print(f"\n[{i}/{len(videos)}] {v}")
        try:
            region = fixed or resolve_region(v, a.threads, log=lambda s: print("  " + s))
            segs = extract_ocr(v, region, a.fps, threads=a.threads,
                               progress=lambda pct, _: print(f"\r  进度 {pct:5.1f}%", end="", flush=True),
                               log=lambda s: print("\n  " + s))
            srt, txt = save_outputs(v, segs)
            print(f"  已保存（{len(segs)} 条）：\n    {srt}\n    {txt}")
            done += 1
        except Exception as e:  # noqa: BLE001
            print(f"\n  失败：{e}")
            failed += 1
    print(f"\n完成：成功 {done}，跳过 {skipped}，失败 {failed}，共 {len(videos)} 个视频。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
