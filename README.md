# 图片无损扩容助手（Image Inflate）

一款 Windows 桌面工具：**在不改动任何图像像素、不重新编码的前提下，把图片文件的体积增大到指定大小**。

向图片容器插入格式标准允许的注释 / 私有数据块，解码器会自动跳过这些数据，因此画面与原图逐字节一致，只是文件占用变大。每张处理完都会自动做两重校验：

- 解码像素逐字节比对（画面一致）
- 移除填充块后与原编码数据流比对（原始编码数据未改动）

## 特性

- **真正无损**：不改像素、不重编码，处理结果可逐字节校验
- **指定精确大小**：支持 B / KB / MB / GB 精确指定目标体积，也可按增量或倍数扩容
- **多格式支持**：JPG / JPEG / PNG / GIF / BMP / WEBP / TIFF
- **容错识别**：按文件头魔数识别格式，`.jepg` 等误拼后缀或无扩展名也能处理
- **批量处理**：拖拽文件或文件夹，支持自定义输出目录、覆盖原文件（需确认）
- **开箱即用**：PyInstaller 打包成单文件 `.exe`，无需安装 Python

## 实现原理

| 格式 | 无损填充方式 |
| --- | --- |
| JPG / JPEG | 在 SOS 之前插入 `COM` 注释段（0xFFFE，单段 payload ≤ 65533） |
| PNG | 在 IEND 之前插入 `tEXt` 文本块（含正确的 CRC32） |
| GIF | 在 Trailer 之前插入 `Comment Extension`（0x21 0xFE） |
| BMP | 尾部追加私有数据，并更新文件头 `bfSize` 字段 |
| WEBP | 追加自定义 `JINF` RIFF chunk，并更新 RIFF 尺寸字段 |
| TIFF | 尾部追加私有数据（解码器按 IFD 偏移读取） |

填充数据以 `JINF` 作为标识前缀；所有填充均为标准允许的容器数据，不影响图像解码。

## 使用方法

1. 下载 `Releases` 中的 `图片无损扩容助手.exe`，双击运行（无需安装）。
2. 把图片或文件夹拖入窗口，或点击「添加图片 / 添加文件夹」。
3. 选择扩容方式：
   - **扩大到指定大小**：输入数值 + 单位（B / KB / MB / GB）
   - **在原有基础上增加**：在原体积上追加指定大小
   - **扩大为原来的倍数**：按倍数放大
4. 选择输出位置（默认同目录生成 `原名_inflated.*`）。
5. 点击「开始无损扩容」，日志区显示每张的体积变化与「✔ 像素一致」校验结果。

> 目标体积必须大于原文件，本工具只做扩容，不缩小文件。

## 从源码运行

需要 Python 3.10+：

```bash
pip install -r requirements.txt
python app.py
```

## 打包为单文件 exe

```bash
pip install -r requirements.txt
pyinstaller --noconfirm --onefile --windowed --noupx --name "图片无损扩容助手" app.py
```

生成的可执行文件位于 `dist/` 目录。也可直接运行 `build.bat`（Windows）。

## 运行测试

```bash
python test_image_inflate.py
```

覆盖 6 种格式 × 多种扩容模式 / 单位 × 精确奇数字节对齐，共 30 项用例。

## 目录结构

```
.
├── app.py                  # PyQt6 图形界面
├── image_inflate.py        # 无损扩容核心引擎
├── test_image_inflate.py   # 核心引擎自测
├── requirements.txt        # 依赖清单
├── build.bat               # Windows 一键打包脚本
├── LICENSE                 # MIT 许可证
└── README.md
```

## 注意事项

- 本工具是**给文件填充体积**，不会提升画质或分辨率，也不是图片压缩工具。
- 插入的随机数据可能被个别杀毒软件误报，属正常现象（填充数据不含可执行代码）。
- 若程序异常退出，会在 exe 同目录生成 `error.log` 记录错误信息，便于排查。

## 许可证

[MIT](LICENSE)
