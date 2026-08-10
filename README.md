# MP4 转 MJPEG EXE

`MP4ToMJPEG.exe` 是一个 Windows 图形工具，支持转换单个 MP4，也支持直接批量转换一个文件夹内的 MP4。它生成与 `my0.mjpeg` 同类的裸 MJPEG 文件；最终用户不需要安装 Python、FFmpeg 或配置环境变量。

输出文件是**连续 JPEG 帧组成的裸 MJPEG 流**，而不是 AVI/MP4 视频容器：无音频、无 RIFF/AVI 文件头、每帧为 baseline JPEG，固定 360×360、4:2:0 采样。非正方形输入会直接缩放到 360×360。

## 使用 EXE

双击 `MP4ToMJPEG.exe` 后，选择一种模式。

### 单个 MP4 文件

1. 选择“单个 MP4 文件”。
2. 点击“选择 MP4 文件”，再点击“选择导出位置”；默认导出名为 `<输入名>.mjpeg`。
3. 确认 JPEG 质量值（默认 3，越小质量越高），点击“开始转换”。
4. 若目标文件存在，程序会询问是否覆盖。

### 文件夹批量转换

1. 选择“文件夹批量转换”。
2. 点击“选择输入文件夹”，再点击“选择输出文件夹”。默认输出根目录是输入文件夹旁的 `<输入目录名>_mjpeg`。
3. “递归扫描子文件夹”默认开启；转换结果会保留输入目录的相对层级。例如 `input\sub\clip.mp4` 会导出为 `output\sub\clip.mjpeg`。
4. 默认不覆盖已有 `.mjpeg`，这些文件会被记录为“跳过”，不影响其他 MP4 继续转换。勾选“覆盖已有 .mjpeg 输出”后，程序只会在开始前询问一次确认。
5. 进度条显示整体批量进度，日志会列出每个成功、跳过或失败的文件。单个文件损坏或转换失败不会中断剩余项目。

点击“取消”会停止当前 FFmpeg 任务，删除当前临时半成品，并且不再启动后续文件；已经完成的输出会保留。

## 开发与构建

构建脚本会自行创建虚拟环境、安装 PyInstaller、下载经 SHA-256 校验的 FFmpeg/FFprobe，并构建无控制台的单文件 EXE：

```powershell
.\tools\build_windows_exe.ps1
```

构建产物：`dist\MP4ToMJPEG.exe`。构建机需要可联网访问 PyPI 和 gyan.dev，且已有 Python 3.10+（包含 Tkinter）。运行 EXE 时不需要这些条件。

开发调试保留命令行入口：

```powershell
python .\mp4_to_mjpeg.py "C:\Videos\input" --output-dir "C:\Videos\output" --recursive
```

## 验证

执行单元测试：

```powershell
python -m unittest discover -s tests -v
```

构建脚本也会自动执行测试。测试包含对 `my0.mjpeg` 的格式校验：它应包含 1,500 帧 baseline JPEG，尺寸 360×360，采样为 4:2:0。

对于实际转换结果，可用内置 FFprobe 或任意 FFprobe 执行交叉验证：

```powershell
ffprobe -v error -f mjpeg -count_frames -select_streams v:0 `
  -show_entries stream=codec_name,width,height,pix_fmt,nb_read_frames `
  -of json "C:\Videos\output.mjpeg"
```

预期 `codec_name` 为 `mjpeg`，尺寸为 360×360，像素格式通常为 `yuvj420p`。请不要用播放器对其进行 AVI/MP4 容器识别；该输出是裸 MJPEG 帧流，是否能直接播放取决于目标设备或软件是否支持该格式。

## 第三方组件

FFmpeg/FFprobe 会随 EXE 打包。下载来源、固定 SHA-256 与许可说明见 `THIRD_PARTY_NOTICES.txt`。当前构建使用 gyan.dev 标记为 GPLv3 的 FFmpeg release essentials 包；重新分发前必须遵守相关许可义务。
