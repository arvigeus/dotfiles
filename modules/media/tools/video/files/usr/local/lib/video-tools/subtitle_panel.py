"""OpenSubtitles sidecars for the current video."""

import json
import re
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)


WORKER = Path(__file__).with_name('video_subtitles.py')


class SubtitlePanel(QWidget):
    def __init__(self, video):
        super().__init__()
        self.video = video
        self.worker = QProcess(self)
        self.worker.readyReadStandardOutput.connect(self.receive)
        self.worker.finished.connect(self.stopped)
        self.worker.errorOccurred.connect(self.failed)
        self.pending = None
        self.search_id = ''
        self.page = 0
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                'Search OpenSubtitles by title and video hash. Include S01E02 for an episode.'
            )
        )
        fields = QHBoxLayout()
        layout.addLayout(fields)
        name = video.stem.replace('_', ' ').replace('.', ' ')
        self.title = QLineEdit(
            re.split(r'(?i)\b(?:\d{3,4}p|blu-?ray|web-?dl|webrip|x26[45])\b', name)[
                0
            ].strip()
        )
        self.title.setPlaceholderText('Movie or series title')
        fields.addWidget(self.title, 1)
        fields.addWidget(QLabel('Languages'))
        self.languages = QLineEdit()
        self.languages.setPlaceholderText('en, bg')
        self.languages.setMaximumWidth(140)
        fields.addWidget(self.languages)
        self.search = QPushButton('Search')
        fields.addWidget(self.search)
        self.results = QTreeWidget()
        self.results.setRootIsDecorated(False)
        self.results.setHeaderLabels(
            ['Language', 'Release', 'FPS', 'Downloads', 'Details']
        )
        header = self.results.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.results, 1)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.more = QPushButton('Load more')
        buttons.addWidget(self.more)
        buttons.addStretch()
        self.adapt = QCheckBox('Match video frame rate')
        buttons.addWidget(self.adapt)
        self.download = QPushButton('Download SRT')
        buttons.addWidget(self.download)
        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.message)
        for button in (self.search, self.more, self.download):
            button.setAutoDefault(False)
        for field in (self.title, self.languages):
            field.textChanged.connect(self.reset_results)
            field.returnPressed.connect(self.search.click)
        self.search.clicked.connect(lambda: self.search_page(1))
        self.more.clicked.connect(lambda: self.search_page(self.page))
        self.results.itemSelectionChanged.connect(self.controls)
        self.download.clicked.connect(self.save)
        self.controls()

    def showEvent(self, event):
        super().showEvent(event)
        if self.worker.state() == QProcess.ProcessState.NotRunning:
            self.worker.start(
                sys.executable,
                [
                    '-B',
                    str(WORKER),
                    str(self.video),
                ],
            )
            self.send('defaults')

    def stop(self):
        if self.worker.state() != QProcess.ProcessState.NotRunning:
            self.worker.closeWriteChannel()
            if not self.worker.waitForFinished(250):
                self.worker.kill()
                self.worker.waitForFinished(1000)

    def stopped(self):
        self.pending = None
        self.reset_results()
        self.message.setText(
            'Subtitle service unavailable. Check the Quickshell Movies installation and reopen this tab.'
        )

    def failed(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.stopped()

    def controls(self):
        ready = (
            self.pending is None
            and self.worker.state() == QProcess.ProcessState.Running
        )
        for field in (self.title, self.languages, self.adapt):
            field.setEnabled(ready)
        self.search.setEnabled(ready and bool(self.title.text().strip()))
        self.more.setEnabled(ready and bool(self.page))
        self.download.setEnabled(ready and bool(self.results.selectedItems()))

    def reset_results(self):
        self.page = 0
        self.search_id = ''
        self.results.clear()
        self.message.clear()
        self.controls()

    def send(self, op, **args):
        self.pending = op
        self.controls()
        self.message.setText(
            {
                'defaults': 'Loading languages…',
                'search': 'Searching OpenSubtitles…',
                'download': 'Downloading subtitle…',
            }[op]
        )
        self.worker.write((json.dumps(dict(op=op, **args)) + '\n').encode())

    def search_page(self, page):
        if page == 1:
            self.reset_results()
        self.send(
            'search',
            page=page,
            query=self.title.text(),
            searchId=self.search_id,
            languages=self.languages.text().replace(',', ' ').split(),
        )

    def save(self):
        item = self.results.selectedItems()[0]
        self.send(
            'download',
            fileId=item.data(0, Qt.ItemDataRole.UserRole),
            searchId=self.search_id,
            adapt=self.adapt.isChecked(),
        )

    def receive(self):
        if not self.worker.canReadLine():
            return
        reply = json.loads(bytes(self.worker.readLine()))
        self.pending = None
        if 'error' in reply:
            self.message.setText(reply['error'])
        elif 'items' in reply:
            self.search_id = reply['searchId']
            self.page = reply['nextPage']
            for row in reply['items']:
                details = [
                    label
                    for key, label in [
                        ('hashMatch', 'Hash match'),
                        ('trusted', 'Trusted'),
                        ('hearingImpaired', 'SDH'),
                        ('forced', 'Forced'),
                    ]
                    if row[key]
                ]
                release = row['release'] or row['fileName']
                item = QTreeWidgetItem(
                    [
                        row['language'],
                        release,
                        str(row['fps'] or '—'),
                        str(row['downloads']),
                        ', '.join(details),
                    ]
                )
                item.setToolTip(1, release + '\n' + row['fileName'])
                item.setData(0, Qt.ItemDataRole.UserRole, row['fileId'])
                self.results.addTopLevelItem(item)
            self.message.setText(
                'Select a release to save beside the video.'
                if self.results.topLevelItemCount()
                else 'No matches. Try another title or language.'
            )
        elif 'path' in reply:
            message = 'Saved ' + reply['path']
            if reply.get('remaining') is not None:
                message += f' · {reply["remaining"]} downloads remaining'
            self.message.setText(message)
        else:
            self.languages.setText(', '.join(reply['languages']))
            self.message.setText('Use up to five language codes, separated by commas.')
        self.controls()
