# 视频硬字幕提取 VideoSubExtractor

把视频画面里"烧录"的硬字幕识别出来，导出为 **SRT 字幕**（带时间轴）和 **TXT 纯文本**。

- **不吃算力**：纯 CPU 运行，不需要显卡。一段 20 分钟的 1080p 视频约 1.5 分钟处理完
- **开箱即用**：下载一个 exe 双击就能用，无需安装 Python
- **简单直观**：把视频拖进窗口，在预览画面上框出字幕位置，点"开始提取"
- **批量处理**：一次可以拖入多个视频或整个文件夹

![界面截图](docs/screenshot.png)

## 下载

到 [Releases](../../releases) 页面下载最新的 `VideoSubExtractor.exe`，双击运行。

> 第一次运行时 Windows 可能会弹出"已保护你的电脑"提示（因为 exe 没有数字签名），点"更多信息 → 仍要运行"即可。

## 使用方法

1. 把视频拖进窗口（或点"添加视频…"）。也可以直接把视频拖到 exe 图标上打开
2. 右侧预览中红框是识别区域，默认画面下方 1/4。字幕位置不同时，**在预览画面上按住鼠标上下拖动**重新框选
3. 选择抽帧频率（默认每秒 1 帧），点"开始提取"
4. 完成后，视频同目录下会生成：
   - `视频名.srt`：带时间轴的字幕文件
   - `视频名.txt`：纯文本，一句一行

### 命令行模式

```
VideoSubExtractor.exe --cli 视频1.mp4 视频2.mp4 --region 0.8,1.0 --fps 0.5
```

| 参数 | 说明 |
|---|---|
| `--region 起,止` | 字幕区域，占画面高度的比例，默认 `0.75,1.0` |
| `--fps N` | 每秒抽几帧，默认 `1`；`0.5` 表示每 2 秒一帧 |

## 为什么省算力

| 做法 | 效果 |
|---|---|
| 只裁剪字幕区域识别 | 识别的画面面积只有整张画面的约 1/4 |
| 每秒只取 1 帧 | 30fps 的视频少做 97% 的工作 |
| 字幕区域没变化就跳过识别 | 实测 20 分钟视频 1265 帧中只需识别 321 次 |
| RapidOCR 轻量模型 + 不放大图片 | 每次识别约 0.08 秒（默认设置下约 1.5 秒） |

时间轴精度取决于抽帧频率，默认每秒 1 帧时约 ±1 秒。

## 从源码运行 / 自行打包

需要 Python 3.10+（Windows）。

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python app.py          # 运行图形界面
.\build.bat                          # 打包为 dist\VideoSubExtractor.exe
```

## 致谢

- 文字识别：[RapidOCR](https://github.com/RapidAI/RapidOCR)（基于 PaddleOCR 模型的 ONNX 版本）
- 视频读取：[OpenCV](https://opencv.org/)
- 拖放支持：[tkinterdnd2](https://github.com/Eliav2/tkinterdnd2)

## 许可证

[MIT](LICENSE)
