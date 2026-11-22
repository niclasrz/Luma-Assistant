"""Readable detail view for longer command responses."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QTextEdit, QVBoxLayout, QWidget


class ResponseDialog(QDialog):
    def __init__(self, response: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Luma Response")
        self.setStyleSheet("QDialog { background: palette(window); }")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(500, 240)
        layout = QVBoxLayout(self)
        self.output = QTextEdit(self)
        self.output.setReadOnly(True)
        self.output.setPlainText(response)
        self.output.document().setDocumentMargin(12)
        layout.addWidget(self.output)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
