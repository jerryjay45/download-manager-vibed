#!/usr/bin/env python3
"""Download manager front end for yt-dlp, aria2 and curl."""
import json
import os
import re
import shutil
import signal
import sys
import uuid
from pathlib import Path

from PyQt6.QtCore import QProcess, QStandardPaths, Qt, QTimer
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QHeaderView,
    QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton, QSpinBox,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import core
from aria2 import Aria2

COLUMNS = ["Name", "Tool", "Progress", "Speed", "ETA", "Status"]
NAME, TOOL, PROGRESS, SPEED, ETA, STATUS = range(6)


def kill_tree(pid, force=False):
    if sys.platform == "win32":
        QProcess.startDetached("taskkill", ["/PID", str(pid), "/T", "/F"])
        return
    try:
        os.killpg(pid, signal.SIGKILL if force else signal.SIGTERM)
    except ProcessLookupError:
        pass


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Download Manager")
        self.resize(900, 480)
        self.tools = core.find_tools()
        self.jobs = []
        self.procs = {}  # id(job) -> QProcess
        data = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation))
        data.mkdir(parents=True, exist_ok=True)
        self.state_file = data / "queue.json"
        self.gids = {}  # id(job) -> (job, aria2 download id)
        self.aria2 = Aria2(self.tools["aria2c"], data)
        self._build_ui()
        self.poll = QTimer(self, interval=500)
        self.poll.timeout.connect(self._poll)
        self.poll.start()
        self._load()

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)

        add_row = QHBoxLayout()
        self.url = QLineEdit(placeholderText="Paste a link")
        self.url.returnPressed.connect(self.add)
        self.tool = QComboBox()
        self.tool.addItems(["Auto", "yt-dlp", "aria2c", "curl"])
        self.preset = QComboBox()
        self.preset.addItems(core.PRESETS)
        add_row.addWidget(self.url, 1)
        add_row.addWidget(self.tool)
        add_row.addWidget(self.preset)
        self.quality = QComboBox()
        self.quality.addItems(core.DNXHR)
        self.quality.setToolTip("DNxHR quality")
        self.quality.setEnabled(False)
        self.preset.currentTextChanged.connect(lambda p: self.quality.setEnabled(p == core.RESOLVE))
        add_row.addWidget(self.quality)
        add_row.addWidget(self._button("Add", self.add))
        layout.addLayout(add_row)

        folder_row = QHBoxLayout()
        self.folder = QLineEdit(str(Path.home() / "Downloads"))
        self.limit = QSpinBox(minimum=1, maximum=10, value=3, prefix="At once: ")
        self.limit.valueChanged.connect(lambda _: self._schedule())
        folder_row.addWidget(self.folder, 1)
        folder_row.addWidget(self._button("Choose folder", self._choose_folder))
        folder_row.addWidget(self.limit)
        layout.addLayout(folder_row)

        checks = QHBoxLayout()
        self.checks = {}
        for key, label in (("playlist", "Whole playlist"), ("subs", "Subtitles"), ("thumbnail", "Thumbnail"),
                           ("metadata", "Metadata"), ("sponsorblock", "Remove sponsors")):
            self.checks[key] = QCheckBox(label)
            checks.addWidget(self.checks[key])
        self.langs = QLineEdit("en", placeholderText="Subtitle languages")
        self.langs.setMaximumWidth(100)
        checks.addWidget(self.langs)
        checks.addStretch()
        layout.addLayout(checks)

        more = QHBoxLayout()
        self.cookies = QComboBox()
        self.cookies.addItems(["No cookies", "firefox", "chrome", "chromium", "brave", "edge", "opera", "vivaldi"])
        self.rate = QLineEdit(placeholderText="Speed limit, e.g. 2M")
        self.rate.setMaximumWidth(160)
        self.extra = QLineEdit(placeholderText="Extra yt-dlp arguments")
        more.addWidget(self.cookies)
        more.addWidget(self.rate)
        more.addWidget(self.extra, 1)
        layout.addLayout(more)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(NAME, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table)

        actions = QHBoxLayout()
        for label, slot in (("Pause", self.pause), ("Resume", self.resume),
                            ("Remove", self.remove), ("Missing tools", self.show_missing)):
            actions.addWidget(self._button(label, slot))
        actions.addStretch()
        layout.addLayout(actions)

        missing = [t for t, path in self.tools.items() if not path]
        if missing:
            self.statusBar().showMessage("Not found: " + ", ".join(missing))

    def _button(self, label, slot):
        button = QPushButton(label)
        button.clicked.connect(lambda _: slot())
        return button

    def _choose_folder(self):
        if folder := QFileDialog.getExistingDirectory(self, "Save downloads to", self.folder.text()):
            self.folder.setText(folder)

    def _options(self):
        opts = {key: box.isChecked() for key, box in self.checks.items()}
        opts.update(langs=self.langs.text().strip(), rate=self.rate.text().strip(), extra=self.extra.text().strip(),
                    cookies=self.cookies.currentText() if self.cookies.currentIndex() else "")
        return opts

    # Queue
    def add(self):
        url = self.url.text().strip()
        if not core.valid_url(url):
            self.statusBar().showMessage("Enter an http, https, ftp or magnet link.")
            return
        tool = self.tool.currentText()
        if tool == "Auto":
            tool = core.pick_tool(url, self.tools)
        preset = self.preset.currentText()
        if preset == core.RESOLVE:
            if url.startswith("magnet:"):
                self.statusBar().showMessage("The Resolve preset does not work with magnet links.")
                return
            if not self.tools.get("ffmpeg"):
                self.statusBar().showMessage("The Resolve preset needs ffmpeg. See Missing tools.")
                return
            tool = "yt-dlp"  # also downloads direct video files
        if not self.tools.get(tool):
            self.statusBar().showMessage(f"{tool} is not installed. See Missing tools.")
            return
        opts = self._options()
        if opts["rate"] and not re.fullmatch(r"\d+[KkMm]?", opts["rate"]):
            self.statusBar().showMessage("Speed limit must look like 500K or 2M.")
            return
        try:
            core.split_args(opts["extra"])
        except ValueError:
            self.statusBar().showMessage("Extra arguments have an unclosed quote.")
            return
        self._append({
            "opts": opts,
            "url": url, "tool": tool, "preset": preset, "quality": self.quality.currentText(),
            "phase": "download", "files": [], "paths_file": str(self.state_file.parent / f"{uuid.uuid4().hex}.paths"),
            "folder": os.path.abspath(os.path.expanduser(self.folder.text().strip() or "~/Downloads")),
            "name": core.filename_from_url(url) if tool != "yt-dlp" else url,
            "status": "Queued", "percent": 0, "error": "",
        })
        self.url.clear()
        self._save()
        self._schedule()

    def _append(self, job):
        row = self.table.rowCount()
        self.jobs.append(job)
        self.table.insertRow(row)
        for column in range(len(COLUMNS)):
            self.table.setItem(row, column, QTableWidgetItem())
        self.table.setCellWidget(row, PROGRESS, QProgressBar())
        self._refresh(job)

    def _refresh(self, job):
        row = next((i for i, j in enumerate(self.jobs) if j is job), None)
        if row is None:
            return
        for column, key in ((NAME, "name"), (TOOL, "tool"), (SPEED, "speed"), (ETA, "eta"), (STATUS, "status")):
            self.table.item(row, column).setText(job.get(key, ""))
        self.table.item(row, STATUS).setToolTip(job.get("error", ""))
        self.table.cellWidget(row, PROGRESS).setValue(job["percent"])

    def _selected(self):
        return [self.jobs[i.row()] for i in self.table.selectionModel().selectedRows()]

    def _schedule(self):
        for job in self.jobs:
            if len(self.procs) + len(self.gids) >= self.limit.value():
                break
            if job["status"] == "Queued" and id(job) not in self.procs and id(job) not in self.gids:
                self._start(job)

    # Processes
    def _start(self, job):
        converting = job.get("phase") == "convert"
        needed = "ffmpeg" if converting else job["tool"]
        if not self.tools.get(needed):
            job.update(status="Failed", error=f"{needed} is not installed")
            self._refresh(job)
            return
        try:
            os.makedirs(job["folder"], exist_ok=True)
        except OSError as exc:
            job.update(status="Failed", error=str(exc))
            self._refresh(job)
            return
        if job["tool"] == "aria2c" and not converting:
            self._start_aria2(job)
            return
        if converting:
            # Skip files converted earlier; write to a .part file so a stopped run is never mistaken for done
            while job["files"] and core.convert_output(job["files"][0]).exists():
                job["files"].pop(0)
            if not job["files"]:
                job.update(status="Done", percent=100, speed="", eta="")
                self._refresh(job)
                self._save()
                return
            source = job["files"][0]
            target = core.convert_output(source)
            target.parent.mkdir(exist_ok=True)
            job.update(name=target.name, percent=0, duration=0)
            cmd = core.convert_command(self.tools["ffmpeg"], source, target.with_suffix(".part.mov"), job["quality"])
        else:
            if "paths_file" in job:
                Path(job["paths_file"]).unlink(missing_ok=True)
            cmd = core.build_command(job, self.tools)
        # setsid gives the tool its own process group, so ffmpeg children stop with it
        if sys.platform != "win32" and (setsid := shutil.which("setsid")):
            cmd = [setsid, *cmd]
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda: self._read(job, proc))
        proc.finished.connect(lambda code, _: self._finished(job, code))
        proc.errorOccurred.connect(
            lambda e: e == QProcess.ProcessError.FailedToStart and self._finished(job, 127))
        self.procs[id(job)] = proc
        job.update(status="Converting" if converting else "Downloading", error="")
        self._refresh(job)
        proc.start(cmd[0], cmd[1:])

    def _start_aria2(self, job):
        try:
            self.aria2.start()
            gid = self.aria2.call("addUri", [job["url"]], core.aria2_options(job))
        except OSError as exc:
            job.update(status="Failed", error=str(exc))
        else:
            self.gids[id(job)] = (job, gid)
            job.update(status="Downloading", error="")
        self._refresh(job)

    def _poll(self):
        for job, gid in list(self.gids.values()):
            try:
                info = self.aria2.call("tellStatus", gid)
            except OSError:
                if self.aria2.proc.poll() is not None:
                    job["error"] = "aria2c stopped unexpectedly"
                    self._finished(job, 1)
                continue
            if info.get("followedBy"):  # magnet metadata hands over to the real download
                self.gids[id(job)] = (job, info["followedBy"][0])
                continue
            total, done = int(info["totalLength"]), int(info["completedLength"])
            speed = int(info["downloadSpeed"])
            if total:
                job["percent"] = done * 100 // total
            job["speed"] = core.human_speed(speed)
            left = (total - done) // speed if speed and total else None
            job["eta"] = "" if left is None else f"{left // 3600}:{left // 60 % 60:02}:{left % 60:02}"
            if path := info["files"][0]["path"]:
                job["name"] = Path(path).name
            if info["status"] == "complete":
                self._finished(job, 0)
            elif info["status"] in ("error", "removed"):
                job["error"] = info.get("errorMessage", "")
                self._finished(job, 1)
            else:
                self._refresh(job)

    def _read(self, job, proc):
        text = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        for line in re.split(r"[\r\n]+", text):
            line = line.strip()
            if job.get("phase") == "convert":
                if match := re.search(r"Duration: ([\d:.]+)", line):
                    job["duration"] = core.seconds(match[1])
                elif (match := re.match(r"out_time=([\d:.]+)", line)) and job["duration"]:
                    job["percent"] = min(99, int(core.seconds(match[1]) * 100 / job["duration"]))
                elif line.startswith("speed="):
                    job["speed"] = line[6:]
                elif "Error" in line:
                    job["error"] = line
                continue
            job.update(core.parse_progress(job["tool"], line))
            if match := re.search(r'(?:Destination: |Merging formats into "|\[download\] (?=.+ has already been))([^"]+?)(?= has already been|"|$)', line):
                job["name"] = Path(match[1]).name
            if line.startswith("ERROR") or "[ERROR]" in line or line.startswith("curl:"):
                job["error"] = line
        self._refresh(job)

    def _finished(self, job, code):
        if self.procs.pop(id(job), None) is None and self.gids.pop(id(job), None) is None:
            return
        job.update(speed="", eta="")
        converting = job.get("phase") == "convert"
        if converting:
            target = core.convert_output(job["files"][0])
            part = target.with_suffix(".part.mov")
            if code == 0 and part.exists():
                part.replace(target)
                job["files"].pop(0)
            else:
                part.unlink(missing_ok=True)
        if job["status"] == "Pausing":
            job["status"] = "Paused"
        elif job["status"] != "Removed":
            if code == 0 and not converting and job.get("preset") == core.RESOLVE:
                try:
                    lines = Path(job["paths_file"]).read_text(encoding="utf-8").splitlines()
                    Path(job["paths_file"]).unlink()
                except OSError:
                    lines = []
                if lines:
                    job.update(phase="convert", files=list(dict.fromkeys(lines)), status="Queued", percent=0)
                else:
                    job.update(status="Failed", error="No downloaded file to convert")
            elif code == 0 and converting and job["files"]:
                job["status"] = "Queued"  # next file in the playlist
            elif code == 0:
                job.update(status="Done", percent=100)
            else:
                job.update(status="Failed", error=job["error"] or f"Exit code {code}")
        self._refresh(job)
        self._save()
        self._schedule()

    def _stop(self, job):
        if entry := self.gids.get(id(job)):
            try:
                self.aria2.call("remove", entry[1])  # keeps the partial file for resuming
            except OSError:
                pass
            self._finished(job, 1)
            return
        if proc := self.procs.get(id(job)):
            pid = proc.processId()
            kill_tree(pid)
            QTimer.singleShot(3000, lambda: self.procs.get(id(job)) is proc and kill_tree(pid, True))

    def pause(self):
        for job in self._selected():
            if job["status"] == "Queued":
                job["status"] = "Paused"
            elif job["status"] in ("Downloading", "Converting"):
                job["status"] = "Pausing"
                self._stop(job)
            self._refresh(job)
        self._save()

    def resume(self):
        for job in self._selected():
            if job["status"] in ("Paused", "Failed"):
                job["status"] = "Queued"
                self._refresh(job)
        self._schedule()

    def remove(self):
        """Remove rows from the list. Files on disk are kept."""
        for job in self._selected():
            row = next(i for i, j in enumerate(self.jobs) if j is job)
            job["status"] = "Removed"
            self._stop(job)
            del self.jobs[row]
            self.table.removeRow(row)
        self._save()

    def show_missing(self):
        missing = [t for t, path in self.tools.items() if not path]
        if not missing:
            QMessageBox.information(self, "Missing tools", "All tools are installed.")
            return
        command = core.install_command(missing)
        box = QMessageBox(self)
        box.setWindowTitle("Missing tools")
        box.setText("Not found: " + ", ".join(missing))
        box.setInformativeText(
            (f"Run this in a terminal, then restart the app:\n\n{command}\n\n" if command else "")
            + "Anything not in the command must be installed from its project website.")
        copy = box.addButton("Copy command", QMessageBox.ButtonRole.ActionRole) if command else None
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if copy and box.clickedButton() is copy:
            QApplication.clipboard().setText(command)

    # Persistence
    def _save(self):
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.jobs, indent=1), encoding="utf-8")
        tmp.replace(self.state_file)

    def _load(self):
        try:
            saved = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for job in saved:
            if job["status"] in ("Downloading", "Converting", "Pausing", "Queued"):
                job["status"] = "Paused"
            self._append(job)

    def closeEvent(self, event):
        self.poll.stop()
        for job, _ in self.gids.values():
            job.update(status="Pausing", speed="", eta="")
        self.gids.clear()
        self.aria2.stop()
        for job in self.jobs:
            if proc := self.procs.get(id(job)):
                job["status"] = "Pausing"
                kill_tree(proc.processId())
        for proc in list(self.procs.values()):
            if not proc.waitForFinished(3000):
                kill_tree(proc.processId(), True)
                proc.waitForFinished(1000)
        for job in self.jobs:
            if job["status"] == "Pausing":
                job["status"] = "Paused"
        self._save()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setApplicationName("download-manager-vibed")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
