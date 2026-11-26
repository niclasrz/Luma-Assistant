"""Run this test with the Cocoa Qt plugin to exercise the actual AppKit view."""

from importlib import import_module

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from luma.gui.macos_glass import MacGlass


def test_cocoa_glass_follows_the_qt_window_and_releases_native_windows(app):
    if app.platformName() != "cocoa":
        pytest.skip("Requires a macOS desktop and the Cocoa Qt plugin")
    appkit = import_module("AppKit")
    objc = import_module("objc")
    window = QWidget(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
    window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    window.setGeometry(120, 120, 420, 300)
    window.show()
    app.processEvents()
    qt_view = objc.objc_object(c_void_p=int(window.winId()))
    native = qt_view.window()

    def glass_windows() -> int:
        return sum(
            owner.contentView() is not None and owner.contentView().isKindOfClass_(appkit.NSGlassEffectView)
            for owner in appkit.NSApplication.sharedApplication().windows()
        )

    before = glass_windows()
    try:
        for offset in (0, 10, 20):
            with objc.autorelease_pool():
                material = MacGlass.attach(window, 20, dark=False)
                assert material is not None and material.backend == "NSGlassEffectView"
                try:
                    peer, = native.childWindows()
                    assert native.contentView() == qt_view and peer.ignoresMouseEvents()
                    assert peer.contentView().cornerRadius() == 20
                    window.setGeometry(130 + offset, 140 + offset, 430 + offset, 310 + offset)
                    QTest.qWait(30)
                    assert peer.frame() == native.frame()
                    assert glass_windows() == before + 1
                finally:
                    material.detach()
                assert not native.childWindows()
            assert glass_windows() == before
    finally:
        window.close()
