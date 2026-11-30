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

_ENGINE = None


def get_engine(max_width=960):
    """RapidOCR 引擎只加载一次。"""
    global _ENGINE
    if _ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        # 默认会把短边放大到 736，宽扁的字幕条会被放大成巨图，慢 10 倍以上；
        # 改为长边不超过 960 且不放大；字幕都是横排，关掉方向分类。
        _ENGINE = RapidOCR(det_limit_type="max", det_limit_side_len=max_width, use_cls=False)
    return _ENGINE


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


def similar(a: str, b: str, th: float = 0.8) -> bool:
    if a == b:
        return True
    if not a or not b:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= th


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
                min_score=0.6, min_dur=0.3, max_width=960,
                progress=None, log=print, should_stop=None):
    """
    progress(百分比 0-100, 已识别文本或 None)
    log(字符串)
    should_stop() -> True 时提前结束
    """
    import cv2
    import numpy as np

    engine = get_engine(max_width)
    cap = cv2.VideoCapture(video)
    if not cap.isOpened():
        raise RuntimeError(f"无法打开视频：{video}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, int(round(fps / sample_fps)))
    log(f"帧率 {fps:.2f}，时长 {total / fps / 60:.1f} 分钟，每 {step} 帧取 1 帧")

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
                # 按从上到下、从左到右排序后拼接
                result.sort(key=lambda r: (round(r[0][0][1] / 20), r[0][0][0]))
                text = " ".join(r[1].strip() for r in result if r[2] >= min_score).strip()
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

    # 合并连续相同/相似文本
    interval = step / fps
    segs = []
    for t, text in raw:
        if segs and similar(segs[-1][2], text):
            segs[-1][1] = t + interval
            if len(text) > len(segs[-1][2]):      # 保留识别更完整的版本
                segs[-1][2] = text
        else:
            segs.append([t, t + interval, text])
    return [(s, e, txt) for s, e, txt in segs if txt and e - s >= min_dur]


# ---------------------------------------------------------------- 命令行
def main():
    p = argparse.ArgumentParser(description="轻量视频硬字幕提取（画面 OCR）")
    p.add_argument("video", nargs="+", help="视频文件（可多个）")
    p.add_argument("--region", default="0.75,1.0",
                   help="字幕区域，画面高度的比例 起,止（默认 0.75,1.0 即下方 1/4）")
    p.add_argument("--fps", type=float, default=1.0,
                   help="每秒抽帧数（默认 1；0.5 = 每 2 秒一帧）")
    a = p.parse_args()

    region = tuple(float(x) for x in a.region.split(","))
    for v in a.video:
        if not os.path.isfile(v):
            print(f"找不到文件：{v}")
            continue
        print(f"\n=== {v} ===")
        try:
            segs = extract_ocr(v, region, a.fps,
                               progress=lambda pct, _: print(f"\r  进度 {pct:5.1f}%", end="", flush=True),
                               log=lambda s: print("\n  " + s))
            srt, txt = save_outputs(v, segs)
            print(f"  已保存（{len(segs)} 条）：\n    {srt}\n    {txt}")
        except Exception as e:  # noqa: BLE001
            print(f"\n  失败：{e}")


if __name__ == "__main__":
    sys.exit(main())
