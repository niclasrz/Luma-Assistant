"""Initial setup and local folder permissions."""

import sqlite3
import sys
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from luma.gui.model_setup import ModelSetupDialog
from luma.paths import application_settings
from luma.search.catalog import custom_folders, index_options, needs_setup, save_folders
from luma.weather.locate import DEFAULT_PLACE_KEY


class SetupDialog(QDialog):
    def __init__(self, db_path, parent=None):
        super().__init__(parent)
        self.db_path = db_path
        self.saved_mode, exclusions = index_options(db_path)
        self.setStyleSheet("QDialog { background: palette(window); }")
        self.setWindowTitle("Luma Setup")
        self.resize(490, 360)
        layout = QVBoxLayout(self)
        self.mode = QComboBox()
        self.mode.addItem("Recommended · Desktop, Documents, Downloads", "recommended")
        self.mode.addItem("Custom folders", "custom")
        self.mode.addItem("Entire PC" if sys.platform == "win32" else "Entire Mac", "entire")
        self.mode.addItem("Off · don't search files", "off")
        self.mode.setCurrentIndex(self.mode.findData("recommended" if needs_setup(db_path) else self.saved_mode))
        layout.addWidget(self.mode)
        self.description = QLabel()
        self.description.setWordWrap(True)
        layout.addWidget(self.description)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.list = self._folder_tab("Custom folders", "Add Folder…")
        self.list.addItems([str(path) for path in custom_folders(db_path)])
        self.exclusions = self._folder_tab("Exclusions", "Exclude Folder…")
        self.exclusions.addItems([str(path) for path in exclusions])
        self.mode.currentIndexChanged.connect(self._update_mode)
        self._update_mode()

        models = QPushButton("Speech and Optional Models…")
        models.setToolTip("Model downloads and weather need internet. Voice use may request microphone access. "
                          "Weather for your current location may request location access.")
        models.clicked.connect(lambda: ModelSetupDialog(self).exec())
        layout.addWidget(models)
        self.weather_settings = application_settings()
        layout.addWidget(QLabel("Default weather location (used when your current location is unavailable):"))
        self.default_place = QLineEdit(str(self.weather_settings.value(DEFAULT_PLACE_KEY, "") or ""))
        self.default_place.setPlaceholderText("City, optionally with country, e.g. Zürich, Switzerland")
        self.default_place.setAccessibleName("Default weather location")
        self.default_place.setMaxLength(120)
        layout.addWidget(self.default_place)
        self.location_settings = None
        self.latitude = None
        self.longitude = None
        if sys.platform == "win32":
            self.location_settings = application_settings()
            layout.addWidget(QLabel("Weather location (latitude, longitude; optional):"))
            row = QHBoxLayout()
            self.latitude = QLineEdit(str(self.location_settings.value("weather_latitude", "")))
            self.longitude = QLineEdit(str(self.location_settings.value("weather_longitude", "")))
            self.latitude.setPlaceholderText("Latitude e.g. 47.57")
            self.longitude.setPlaceholderText("Longitude e.g. 8.52")
            row.addWidget(self.latitude)
            row.addWidget(self.longitude)
            layout.addLayout(row)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _folder_tab(self, title, add_label):
        page = QWidget()
        layout = QVBoxLayout(page)
        items = QListWidget()
        layout.addWidget(items)
        row = QHBoxLayout()
        add = QPushButton(add_label)
        add.clicked.connect(lambda: self.choose(items))
        remove = QPushButton("Remove")
        remove.setEnabled(False)
        items.currentRowChanged.connect(lambda index: remove.setEnabled(index >= 0))
        remove.clicked.connect(lambda: items.takeItem(items.currentRow()))
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch()
        layout.addLayout(row)
        self.tabs.addTab(page, title)
        return items

    def _update_mode(self):
        mode = self.mode.currentData()
        self.tabs.setTabEnabled(0, mode == "custom")
        self.description.setText({
            "recommended": "Search your Desktop, Documents and Downloads. Save to approve these folders.",
            "custom": "Choose the folders Luma may search.",
            "entire": "Search accessible local files on the startup disk. System areas, app internals, "
                      "hidden folders, caches and temporary folders are skipped. "
                      "Operating-system permissions still apply.",
            "off": "Luma won't index or open files by name. You can turn this on again here.",
        }[mode])

    def add_path(self, path, items=None):
        if items is None:
            items = self.list
        if str(path) not in [items.item(i).text() for i in range(items.count())]:
            items.addItem(str(path))

    def choose(self, items):
        path = QFileDialog.getExistingDirectory(self, "Choose Folder")
        if path:
            self.add_path(path, items)

    def accept(self):
        mode = self.mode.currentData()
        if mode == "entire" and self.saved_mode != "entire":
            answer = QMessageBox.warning(
                self, "Index the entire computer?",
                "This scans accessible files on the startup disk and stores filenames and paths locally. "
                "It may use disk space, CPU and battery, and include private filenames. "
                "Add exclusions before saving if needed. Operating-system permissions still apply.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        selected = [Path(self.list.item(i).text()) for i in range(self.list.count())]
        if mode == "custom" and not selected:
            QMessageBox.information(self, "Add a folder",
                                    "Add at least one folder, choose Recommended, or choose Off to turn file search off.")
            return
        if mode == "recommended":
            locations = (QStandardPaths.StandardLocation.DesktopLocation,
                         QStandardPaths.StandardLocation.DocumentsLocation,
                         QStandardPaths.StandardLocation.DownloadLocation)
            selected = []
            for location in locations:
                path = QStandardPaths.writableLocation(location)
                if path and Path(path).is_dir():
                    selected.append(Path(path))
        exclusions = [Path(self.exclusions.item(i).text()) for i in range(self.exclusions.count())]
        try:
            coordinates = None
            if self.latitude is not None and self.longitude is not None:
                latitude = self.latitude.text().strip()
                longitude = self.longitude.text().strip()
                if latitude or longitude:
                    lat, lon = float(latitude), float(longitude)
                    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                        raise ValueError("Weather coordinates are outside the valid range.")
                    coordinates = (lat, lon)
            place = " ".join(self.default_place.text().split())
            if place and not all(char.isalpha() or char in " ,.-'’" for char in place):
                raise ValueError("Enter the default weather location as a place name, such as Zürich, Switzerland.")
            save_folders(self.db_path, selected, mode=mode, exclusions=exclusions)
            if place:
                self.weather_settings.setValue(DEFAULT_PLACE_KEY, place)
            else:
                self.weather_settings.remove(DEFAULT_PLACE_KEY)
            if self.location_settings is not None:
                if coordinates is None:
                    self.location_settings.remove("weather_latitude")
                    self.location_settings.remove("weather_longitude")
                else:
                    self.location_settings.setValue("weather_latitude", coordinates[0])
                    self.location_settings.setValue("weather_longitude", coordinates[1])
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Folders not saved", str(error))
            return
        super().accept()
