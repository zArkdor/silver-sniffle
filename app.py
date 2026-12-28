# -*- coding: utf-8 -*-
"""图片无损扩容助手 —— 图形界面（PyQt6）。"""
from __future__ import annotations

import sys
from pathlib import Path

from PyQt6.QtCore import Qt, QObject, QThread, pyqtSignal
from PyQt6.QtGui import QDragEnterEvent, QDropEvent
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QProgressBar, QPushButton, QRadioButton, QTableWidget, QTableWidgetItem,
    QTextEdit, QVBoxLayout, QWidget,
)

from image_inflate import (
    ImageInflateError, InflateResult, SUPPORTED_EXTS, compute_target_size,
    detect_format, inflate_file,
)

MODE_KEY = {
    "扩大到指定大小": "target",
    "在原有基础上增加": "increase",
    "扩大为原来的倍数": "scale",
}
FILE_FILTER = "支持的图片 (*.jpg *.jpeg *.jepg *.png *.gif *.bmp *.webp *.tif *.tiff);;所有文件 (*.*)"


def fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 ** 3:
        return f"{n / (1024 * 1024):.2f} MB"
    return f"{n / (1024 ** 3):.2f} GB"


class DropZone(QFrame):
    files_dropped = pyqtSignal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setObjectName("dropZone")
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title = QLabel("把图片或文件夹拖到这里")
        title.setObjectName("dropTitle")
        sub = QLabel("支持 JPG / PNG / GIF / BMP / WEBP / TIFF · 批量处理 · 画面像素零改动")
        sub.setObjectName("dropSub")
        lay.addWidget(title)
        lay.addWidget(sub)
        self.setFixedHeight(104)

    def _active(self, on: bool):
        self.setProperty("active", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._active(True)

    def dragLeaveEvent(self, e):
        self._active(False)

    def dropEvent(self, e: QDropEvent):
        self._active(False)
        paths = [Path(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
        e.acceptProposedAction()


class InflateWorker(QObject):
    started_one = pyqtSignal(int, str)
    finished_one = pyqtSignal(int, object, str)
    all_done = pyqtSignal(int, int)

    def __init__(self, tasks: list[dict]):
        super().__init__()
        self.tasks = tasks
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        ok = fail = 0
        for t in self.tasks:
            if self._stop:
                break
            row = t["row"]
            self.started_one.emit(row, t["src"].name)
            try:
                res = inflate_file(
                    t["src"], t["dst"], t["mode"], t["value"], t["unit"], verify=True
                )
                ok += 1
                self.finished_one.emit(row, res, "")
            except Exception as exc:  # noqa: BLE001
                fail += 1
                self.finished_one.emit(row, None, str(exc))
        self.all_done.emit(ok, fail)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("图片无损扩容助手 — 只增大文件体积，不改一个像素")
        self.resize(1020, 780)
        self.files: list[Path] = []
        self.fmt_cache: dict[Path, str] = {}
        self.thread: QThread | None = None
        self.worker: InflateWorker | None = None
        self._build_ui()
        self._refresh_preview()

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(12)

        title = QLabel("图片无损扩容助手")
        title.setObjectName("appTitle")
        desc = QLabel(
            "向图片容器插入标准注释 / 私有数据块来增大文件体积，不改动任何像素、不重新编码；"
            "每张处理完自动逐字节校验「画面一致」与「原始编码数据未改动」。"
        )
        desc.setObjectName("appDesc")
        desc.setWordWrap(True)
        v.addWidget(title)
        v.addWidget(desc)

        self.drop = DropZone()
        self.drop.files_dropped.connect(self.add_paths)
        v.addWidget(self.drop)

        bar = QHBoxLayout()
        btn_add = QPushButton("添加图片…")
        btn_folder = QPushButton("添加文件夹…")
        btn_clear = QPushButton("清空列表")
        for b in (btn_add, btn_folder, btn_clear):
            b.setObjectName("toolBtn")
        btn_add.clicked.connect(self.pick_files)
        btn_folder.clicked.connect(self.pick_folder)
        btn_clear.clicked.connect(self.clear_files)
        bar.addWidget(btn_add)
        bar.addWidget(btn_folder)
        bar.addWidget(btn_clear)
        bar.addStretch()
        self.count_label = QLabel("共 0 个文件")
        self.count_label.setObjectName("hint")
        bar.addWidget(self.count_label)
        v.addLayout(bar)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["文件", "格式", "原始大小", "目标大小", "状态"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in (1, 2, 3, 4):
            self.table.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setFixedHeight(200)
        v.addWidget(self.table)

        gb = QGroupBox("扩容设置")
        gv = QVBoxLayout(gb)
        row1 = QHBoxLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(list(MODE_KEY.keys()))
        self.mode_combo.currentTextChanged.connect(self._on_mode_changed)
        self.value_spin = QDoubleSpinBox()
        self.value_spin.setRange(0.001, 1 << 30)
        self.value_spin.setDecimals(3)
        self.value_spin.setValue(10.0)
        self.unit_combo = QComboBox()
        self.unit_combo.addItems(["B", "KB", "MB", "GB"])
        self.unit_combo.setCurrentText("MB")
        self.unit_combo.currentTextChanged.connect(self._refresh_preview)
        self.value_spin.valueChanged.connect(self._refresh_preview)
        row1.addWidget(QLabel("方式："))
        row1.addWidget(self.mode_combo)
        row1.addWidget(QLabel("数值："))
        row1.addWidget(self.value_spin)
        row1.addWidget(self.unit_combo)
        row1.addWidget(QLabel("（倍数模式下单位为「倍」，忽略右侧单位）"))
        row1.addStretch()
        gv.addLayout(row1)

        row2 = QHBoxLayout()
        self.out_same = QRadioButton("输出到原目录（文件名加 _inflated）")
        self.out_custom = QRadioButton("输出到指定目录：")
        self.out_same.setChecked(True)
        row2.addWidget(self.out_same)
        row2.addWidget(self.out_custom)
        self.out_dir = QLineEdit()
        self.out_dir.setPlaceholderText("选择输出文件夹…")
        self.out_dir.setEnabled(False)
        btn_out = QPushButton("浏览…")
        btn_out.setObjectName("toolBtn")
        btn_out.setEnabled(False)
        row2.addWidget(self.out_dir, 1)
        row2.addWidget(btn_out)
        self.out_custom.toggled.connect(
            lambda on: (self.out_dir.setEnabled(on), btn_out.setEnabled(on))
        )
        btn_out.clicked.connect(self.pick_out_dir)
        gv.addLayout(row2)

        row3 = QHBoxLayout()
        self.overwrite = QCheckBox("直接覆盖原文件（谨慎，覆盖后无法恢复原体积）")
        row3.addWidget(self.overwrite)
        row3.addStretch()
        gv.addLayout(row3)
        v.addWidget(gb)

        self.progress = QProgressBar()
        self.progress.setValue(0)
        self.progress.setFormat("就绪")
        v.addWidget(self.progress)

        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setFixedHeight(130)
        v.addWidget(self.log, 1)

        footer = QHBoxLayout()
        self.start_btn = QPushButton("开始无损扩容")
        self.start_btn.setObjectName("primaryBtn")
        self.start_btn.clicked.connect(self.start)
        footer.addStretch()
        footer.addWidget(self.start_btn)
        footer.addStretch()
        v.addLayout(footer)
        self._apply_style()

    def _apply_style(self):
        self.setStyleSheet("""
            QWidget { background: #1b1d2a; color: #e8eaf2;
                      font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif; font-size: 13px; }
            QMainWindow { background: #1b1d2a; }
            #appTitle { font-size: 22px; font-weight: 700; color: #f5f6ff; }
            #appDesc { color: #9aa0bc; font-size: 12px; }
            #hint { color: #8b92b0; font-size: 12px; }
            #dropZone { background: #232638; border: 2px dashed #4a5180; border-radius: 10px; }
            #dropZone[active="true"] { background: #2c3150; border-color: #7c8dff; }
            #dropTitle { font-size: 16px; font-weight: 600; color: #dfe3ff; }
            #dropSub { font-size: 12px; color: #8b92b0; }
            QGroupBox { border: 1px solid #343952; border-radius: 8px; margin-top: 8px; padding-top: 14px; }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; color: #b9c0e0; }
            QTableWidget { background: #171923; border: 1px solid #343952; border-radius: 6px;
                           gridline-color: #2c3045; selection-background-color: #2f3557; }
            QHeaderView::section { background: #232638; color: #b9c0e0; border: none;
                                   padding: 6px; font-weight: 600; }
            QLineEdit, QComboBox, QDoubleSpinBox { background: #141620; border: 1px solid #3b415e;
                                                   border-radius: 5px; padding: 5px 8px; color: #eef0ff; }
            QPushButton { background: #2b3049; border: 1px solid #3b415e; border-radius: 6px;
                          padding: 7px 14px; color: #e8eaf2; }
            QPushButton:hover { background: #363c5c; }
            #primaryBtn { background: #5b6cff; border: none; font-size: 14px; font-weight: 600;
                          padding: 10px 34px; }
            #primaryBtn:hover { background: #6f7dff; }
            #primaryBtn:disabled { background: #3a3f5c; color: #888ea8; }
            QProgressBar { background: #141620; border: 1px solid #343952; border-radius: 5px;
                           text-align: center; height: 20px; color: #dfe3ff; }
            QProgressBar::chunk { background: #5b6cff; border-radius: 4px; }
            QTextEdit { background: #141620; border: 1px solid #343952; border-radius: 6px; color: #c8cde6; }
            QRadioButton, QCheckBox { spacing: 8px; }
        """)

    def _append_log(self, text: str):
        self.log.append(text)

    def _fmt_of(self, p: Path) -> str:
        if p not in self.fmt_cache:
            try:
                with p.open("rb") as f:
                    self.fmt_cache[p] = detect_format(f.read(16))
            except Exception:  # noqa: BLE001
                self.fmt_cache[p] = "未知"
        return self.fmt_cache[p]

    def _is_supported(self, p: Path) -> bool:
        # 先按扩展名快速判断；扩展名不认识时按文件头魔数兜底，
        # 兼容 .jepg 之类的误拼后缀或无扩展名图片
        if p.suffix.lower() in SUPPORTED_EXTS:
            return True
        return self._fmt_of(p) != "未知"

    def add_paths(self, paths: list[Path]):
        added = []
        for p in paths:
            if p.is_dir():
                for child in sorted(p.rglob("*")):
                    if child.is_file() and self._is_supported(child):
                        added.append(child)
            elif p.is_file() and self._is_supported(p):
                added.append(p)
        new = [x for x in added if x not in self.files]
        self.files.extend(new)
        self._rebuild_table()
        if added and not new:
            self._append_log("所选文件均已在列表中。")
        else:
            self._append_log(f"已添加 {len(new)} 个图片文件。")

    def pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择图片", "", FILE_FILTER)
        if files:
            self.add_paths([Path(f) for f in files])

    def pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "选择文件夹")
        if d:
            self.add_paths([Path(d)])

    def pick_out_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if d:
            self.out_dir.setText(d)

    def clear_files(self):
        self.files.clear()
        self.fmt_cache.clear()
        self._rebuild_table()
        self._append_log("列表已清空。")

    def _mode_value(self):
        return MODE_KEY[self.mode_combo.currentText()], self.value_spin.value(), self.unit_combo.currentText()

    def _on_mode_changed(self):
        is_scale = MODE_KEY[self.mode_combo.currentText()] == "scale"
        self.unit_combo.setEnabled(not is_scale)
        if is_scale:
            self.value_spin.setRange(1.001, 1000)
            self.value_spin.setDecimals(3)
            self.value_spin.setValue(2.0)
        else:
            self.value_spin.setRange(0.001, 1 << 30)
            self.value_spin.setValue(10.0)
        self._refresh_preview()

    def _target_of(self, src: Path) -> int | None:
        try:
            return compute_target_size(src.stat().st_size, *self._mode_value())
        except (OSError, ImageInflateError):
            return None

    def _rebuild_table(self):
        self.table.setRowCount(len(self.files))
        for i, f in enumerate(self.files):
            size = f.stat().st_size if f.exists() else 0
            self.table.setItem(i, 0, QTableWidgetItem(str(f)))
            self.table.setItem(i, 1, QTableWidgetItem(self._fmt_of(f)))
            self.table.setItem(i, 2, QTableWidgetItem(fmt_size(size)))
            self.table.setItem(i, 3, QTableWidgetItem("—"))
            self.table.setItem(i, 4, QTableWidgetItem("待处理"))
        self.count_label.setText(f"共 {len(self.files)} 个文件")
        self._refresh_preview()

    def _refresh_preview(self):
        for i, f in enumerate(self.files):
            t = self._target_of(f)
            self.table.setItem(i, 3, QTableWidgetItem(fmt_size(t) if t else "—"))

    def _next_dst(self, src: Path) -> Path:
        if self.overwrite.isChecked():
            return src
        base = Path(self.out_dir.text().strip()) if (
            self.out_custom.isChecked() and self.out_dir.text().strip()
        ) else src.parent
        base.mkdir(parents=True, exist_ok=True)
        stem, ext, idx = src.stem, src.suffix, 0
        while True:
            name = f"{stem}_inflated" + (f"_{idx}" if idx else "") + ext
            cand = base / name
            if not cand.exists() and cand != src:
                return cand
            idx += 1

    def start(self):
        if not self.files:
            QMessageBox.information(self, "提示", "请先添加至少一张图片。")
            return
        mode, value, unit = self._mode_value()
        tasks = []
        for row, f in enumerate(self.files):
            if not f.exists():
                self._append_log(f"[跳过] 文件不存在：{f}")
                continue
            try:
                self._fmt_of(f)
                if self.fmt_cache[f] == "未知":
                    raise ImageInflateError("不支持的图片格式")
                compute_target_size(f.stat().st_size, mode, value, unit)
            except Exception as exc:  # noqa: BLE001
                self._append_log(f"[跳过] {f.name}：{exc}")
                continue
            tasks.append({
                "row": row, "src": f, "dst": self._next_dst(f),
                "mode": mode, "value": value, "unit": unit,
            })
        if not tasks:
            QMessageBox.warning(
                self, "无法处理",
                "没有可处理的文件：请检查图片格式，以及目标体积是否大于原文件。",
            )
            return
        if self.overwrite.isChecked():
            r = QMessageBox.warning(
                self, "确认覆盖",
                f"将直接覆盖 {len(tasks)} 个原文件，覆盖后无法恢复原体积，确定继续吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if r != QMessageBox.StandardButton.Yes:
                return

        self.start_btn.setEnabled(False)
        self.progress.setRange(0, len(tasks))
        self.progress.setValue(0)
        self.progress.setFormat("处理中 %p%")
        self._append_log(f"开始处理 {len(tasks)} 个文件…")

        self.thread = QThread()
        self.worker = InflateWorker(tasks)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.started_one.connect(self._on_started)
        self.worker.finished_one.connect(self._on_finished)
        self.worker.all_done.connect(self._on_all_done)
        self.thread.finished.connect(self.thread.deleteLater)
        self.thread.start()

    def _on_started(self, idx: int, name: str):
        self.table.setItem(idx, 4, QTableWidgetItem("处理中…"))

    def _on_finished(self, idx: int, res: InflateResult | None, err: str):
        if res is None:
            self.table.setItem(idx, 4, QTableWidgetItem("失败"))
            self._append_log(f"[失败] {self.files[idx].name}：{err}")
        else:
            self.table.setItem(idx, 4, QTableWidgetItem("✔ 像素一致"))
            self.table.setItem(idx, 3, QTableWidgetItem(fmt_size(res.new_size)))
            self._append_log(
                f"[完成] {res.src.name} ({res.fmt})  {fmt_size(res.original_size)} → "
                f"{fmt_size(res.new_size)}  | 新增 {res.blocks_added} 块 | "
                f"{res.detail} → {res.dst.name}"
            )
        self.progress.setValue(self.progress.value() + 1)

    def _on_all_done(self, ok: int, fail: int):
        self.start_btn.setEnabled(True)
        self.progress.setFormat(f"完成：成功 {ok}，失败 {fail}")
        self._append_log(f"全部结束：成功 {ok} 个，失败 {fail} 个。")
        if self.thread:
            self.thread.quit()
            self.thread.wait(1000)


def _install_excepthook():
    """兜底：把未捕获异常写入日志并弹窗，避免 --windowed 下静默闪退。"""
    import traceback
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
    log_path = base / "error.log"

    def hook(exc_type, exc, tb):
        detail = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            log_path.write_text(detail, encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        try:
            QMessageBox.critical(
                None, "程序出错",
                f"发生异常：{exc}\n\n详情已保存至：\n{log_path}",
            )
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = hook


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("图片无损扩容助手")
    _install_excepthook()
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
