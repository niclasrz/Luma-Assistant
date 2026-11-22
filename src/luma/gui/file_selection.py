"""Compact file picker for ambiguous matches and recovery."""

from datetime import date, datetime

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from luma.core.command import file_selection_command
from luma.search.matcher import FileMatch, FileSearch


class FileSelectionDialog(QDialog):
    listen_requested = Signal()

    def __init__(self, search: FileSearch, parent: QWidget | None = None):
        super().__init__(parent)
        self.search = search
        self.selected: FileMatch | None = None
        self.visible_matches: list[FileMatch] = []
        self.setWindowTitle("Choose File")
        self.resize(660, 310)
        self.setStyleSheet("""
            QDialog { background: palette(window); }
            QTreeWidget { background: palette(base); border: 1px solid palette(mid);
                          border-radius: 8px; padding: 4px; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        controls = QHBoxLayout()
        self.sort = QComboBox()
        self.sort.setAccessibleName("Sort files")
        self.sort.addItems(["Best match", "Newest first", "Oldest first"])
        self.date_kind = QComboBox()
        self.date_kind.setAccessibleName("File date type")
        self.date_kind.addItem("Date modified")
        if any(match.created is not None for match in search.matches):
            self.date_kind.addItem("Date created")
        self.filter = QCheckBox("Filter dates")
        controls.addWidget(self.sort)
        controls.addStretch()
        controls.addWidget(self.date_kind)
        controls.addWidget(self.filter)
        layout.addLayout(controls)

        self.dates = QWidget()
        dates = QHBoxLayout(self.dates)
        dates.setContentsMargins(0, 0, 0, 0)
        self.start_date = QDateEdit(QDate.currentDate())
        self.end_date = QDateEdit(QDate.currentDate())
        for label, field in (("From", self.start_date), ("Through", self.end_date)):
            text = QLabel(label)
            text.setBuddy(field)
            dates.addWidget(text)
            field.setAccessibleName(f"{label} date")
            field.setCalendarPopup(True)
            dates.addWidget(field)
            field.dateChanged.connect(self.refresh)
        dates.addStretch()
        layout.addWidget(self.dates)

        self.files = QTreeWidget()
        self.files.setAccessibleName("Matching files")
        self.files.setHeaderLabels(["Name", "Parent folder", "Type", "Date modified"])
        self.files.setRootIsDecorated(False)
        self.files.setAlternatingRowColors(True)
        self.files.setUniformRowHeights(True)
        for column, width in enumerate((175, 235, 55, 140)):
            self.files.setColumnWidth(column, width)
        self.files.itemActivated.connect(lambda *_: self.accept())
        self.files.itemSelectionChanged.connect(self._update_open)
        layout.addWidget(self.files)

        footer = QHBoxLayout()
        self.status = QLabel()
        footer.addWidget(self.status, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel)
        self.open_button = buttons.button(QDialogButtonBox.StandardButton.Open)
        self.listen = buttons.addButton("Speak Selection", QDialogButtonBox.ButtonRole.ActionRole)
        self.listen.setToolTip("Say “the first one”, “show newer files”, “show older files” or “cancel”.")
        self.listen.clicked.connect(self.listen_requested.emit)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        layout.addLayout(footer)

        self.sort.currentIndexChanged.connect(self.refresh)
        self.date_kind.currentIndexChanged.connect(self.refresh)
        self.filter.toggled.connect(self.refresh)
        self.refresh()
        self.files.setFocus()

    def refresh(self, *_: object) -> None:
        selected = self.files.currentItem()
        previous = selected.data(0, Qt.ItemDataRole.UserRole) if selected is not None else None
        self.dates.setVisible(self.filter.isChecked())
        matches = list(self.search.matches)
        if self.filter.isChecked():
            first, last = self.start_date.date(), self.end_date.date()
            start = date(first.year(), first.month(), first.day())
            end = date(last.year(), last.month(), last.day())
            matches = [match for match in matches
                       if (day := self._date(match)) is not None and start <= day.date() <= end]
        if self.sort.currentIndex():
            dated: list[tuple[datetime, FileMatch]] = []
            undated: list[FileMatch] = []
            for match in matches:
                value = self._date(match)
                if value is None:
                    undated.append(match)
                else:
                    dated.append((value, match))
            dated.sort(key=lambda entry: entry[0], reverse=self.sort.currentIndex() == 1)
            matches = [match for _, match in dated] + undated
        self.files.headerItem().setText(3, self.date_kind.currentText())
        self.visible_matches = matches
        self.files.clear()
        for match in matches:
            path = match.path
            date_value = self._date(match)
            item = QTreeWidgetItem([path.name, str(path.parent), path.suffix.lstrip("."),
                                    date_value.strftime("%x %H:%M") if date_value else "—"])
            item.setData(0, Qt.ItemDataRole.UserRole, match)
            item.setToolTip(0, str(path))
            item.setToolTip(1, str(path.parent))
            self.files.addTopLevelItem(item)
            if match == previous:
                self.files.setCurrentItem(item)
        first_item = self.files.topLevelItem(0)
        if first_item is not None and self.files.currentItem() is None:
            self.files.setCurrentItem(first_item)
        self.status.setText(f"{len(matches):,} matches" if matches else "No files match these dates.")
        self._update_open()

    def _date(self, match: FileMatch) -> datetime | None:
        return match.created if self.date_kind.currentIndex() == 1 else match.modified

    def _update_open(self) -> None:
        self.open_button.setEnabled(bool(self.files.selectedItems()))

    def accept(self) -> None:
        items = self.files.selectedItems()
        match = items[0].data(0, Qt.ItemDataRole.UserRole) if items else None
        if isinstance(match, FileMatch):
            self.selected = match
            super().accept()

    def handle_voice(self, transcript: str) -> None:
        action = file_selection_command(transcript)
        if action == "cancel":
            self.reject()
        elif action == "newer":
            self.sort.setCurrentIndex(1)
        elif action == "older":
            self.sort.setCurrentIndex(2)
        elif isinstance(action, int) and action < len(self.visible_matches):
            item = self.files.topLevelItem(action)
            if item is not None:
                self.files.setCurrentItem(item)
                self.accept()
        else:
            self.status.setText("Choose a row, or say its position, newer files, older files or cancel.")
