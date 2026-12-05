"""The playback content displayed inside the existing AppKit status panel."""

from importlib import import_module

from luma.gui.status_pill import Indication
from luma.playback import COLLAPSE, EXPAND, NEXT, PAUSE, PLAY, PREVIOUS

AppKit = import_module("AppKit")
objc = import_module("objc")

_SYMBOLS = {
    EXPAND: "chevron.down", COLLAPSE: "chevron.up", PLAY: "play.fill", PAUSE: "pause.fill",
    PREVIOUS: "backward.end.fill", NEXT: "forward.end.fill",
}


class _ControlTarget(AppKit.NSObject):
    def initWithAction_seek_(self, action, seek):
        target = objc.super(_ControlTarget, self).init()
        if target is not None:
            target._action, target._seek = action, seek
        return target

    def pressed_(self, sender):
        self._action(str(sender.accessibilityLabel()))

    def seek_(self, sender):
        self._seek(float(sender.doubleValue()))


class _FirstClickSlider(AppKit.NSSlider):
    def acceptsFirstMouse_(self, _event):
        return True


class PlaybackView:
    def __init__(self, content, button_type, font, action, seek):
        self.root = AppKit.NSView.alloc().initWithFrame_(AppKit.NSZeroRect)
        content.addSubview_(self.root)
        self.target = _ControlTarget.alloc().initWithAction_seek_(action, seek)
        self.cover = AppKit.NSImageView.alloc().initWithFrame_(AppKit.NSZeroRect)
        self.cover.setImageScaling_(AppKit.NSImageScaleProportionallyUpOrDown)
        self.cover.setAccessibilityElement_(False)
        self.cover.setWantsLayer_(True)
        self.cover.layer().setMasksToBounds_(True)
        self.cover.layer().setCornerRadius_(6)
        self.root.addSubview_(self.cover)
        self.track = self._label(font)
        self.artist = self._label(self._font(11.5))
        self.time = self._label(self._font(10.5))
        self.time.setAlignment_(AppKit.NSTextAlignmentRight)
        self.progress = AppKit.NSProgressIndicator.alloc().initWithFrame_(AppKit.NSZeroRect)
        self.progress.setIndeterminate_(False)
        self.progress.setMaxValue_(1.0)
        self.progress.setControlSize_(AppKit.NSControlSizeSmall)
        self.progress.setAccessibilityElement_(False)
        self.root.addSubview_(self.progress)
        self.seek = _FirstClickSlider.alloc().initWithFrame_(AppKit.NSZeroRect)
        self.seek.setMinValue_(0.0)
        self.seek.setMaxValue_(1.0)
        self.seek.setContinuous_(False)
        self.seek.setControlSize_(AppKit.NSControlSizeSmall)
        self.seek.setTarget_(self.target)
        self.seek.setAction_("seek:")
        self.seek.setAccessibilityLabel_("Playback position")
        self.root.addSubview_(self.seek)
        self.buttons = {}
        for label, symbol in _SYMBOLS.items():
            button = button_type.buttonWithTitle_target_action_(label, self.target, "pressed:")
            button.setAccessibilityLabel_(label)
            button.setToolTip_(label)
            button.setBordered_(False)
            button.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, label))
            button.setImagePosition_(AppKit.NSImageOnly)
            self.root.addSubview_(button)
            self.buttons[label] = button
        self._art: bytes | None = None

    @staticmethod
    def _font(size: float):
        return AppKit.NSFont.fontWithName_size_("Geist-Regular", size) or AppKit.NSFont.systemFontOfSize_(size)

    def _label(self, font):
        label = AppKit.NSTextField.labelWithString_("")
        label.setFont_(font)
        label.setMaximumNumberOfLines_(1)
        label.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        self.root.addSubview_(label)
        return label

    def layout(self, indication: Indication, width: float, height: float, notched: bool) -> None:
        media = indication.playback
        assert media is not None
        expanded = indication.expanded and height >= 94 and width >= 195
        self.root.setHidden_(False)
        self.root.setFrame_(AppKit.NSMakeRect(0, 0, width, height))
        self.track.setTextColor_(AppKit.NSColor.whiteColor() if notched else AppKit.NSColor.labelColor())
        secondary = AppKit.NSColor.colorWithWhite_alpha_(0.80, 1) if notched else AppKit.NSColor.secondaryLabelColor()
        for label in (self.artist, self.time):
            label.setTextColor_(secondary)
        cover = 42 if expanded else 19
        top = height - 12 if expanded else (height + cover) / 2
        self.cover.setFrame_(AppKit.NSMakeRect(12, top - cover, cover, cover))
        if self._art != media.artwork:
            data = AppKit.NSData.dataWithBytes_length_(media.artwork, len(media.artwork)) if media.artwork else None
            picture = AppKit.NSImage.alloc().initWithData_(data) if data is not None else None
            self.cover.setImage_(picture or AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("music.note", None))
            self._art = media.artwork
        x = 20 + cover
        text_width = max(0, width - x - 37)
        self.track.setFrame_(AppKit.NSMakeRect(x, top - (16 if expanded else 18), text_width, 17))
        self.track.setStringValue_(media.title if expanded else f"{media.state} · {media.source}")
        self.artist.setHidden_(not expanded)
        self.artist.setFrame_(AppKit.NSMakeRect(x, top - 35, max(0, width - x - 14), 15))
        self.artist.setStringValue_(" · ".join(value for value in (media.artist, media.source, media.state) if value))
        value = media.progress if expanded else None
        self.time.setHidden_(value is None)
        self.time.setStringValue_(media.timing if value is not None else "")
        self.time.setFrame_(AppKit.NSMakeRect(width - 96, 29, 84, 14))
        for bar, visible in ((self.seek, media.seek), (self.progress, not media.seek)):
            bar.setHidden_(value is None or not visible)
            bar.setFrame_(AppKit.NSMakeRect(13, 29, max(1, width - 113), 15))
            if value is not None:
                bar.setDoubleValue_(value)
        active = indication.actions if expanded else (EXPAND,)
        for label, button in self.buttons.items():
            button.setHidden_(label not in active)
        toggle = self.buttons[COLLAPSE if expanded else EXPAND]
        toggle.setFrame_(AppKit.NSMakeRect(width - 32, height - 31 if expanded else (height - 24) / 2, 26, 24))
        tools = tuple(label for label in (PREVIOUS, PAUSE if media.playing else PLAY, NEXT) if label in active)
        for index, label in enumerate(tools):
            self.buttons[label].setFrame_(AppKit.NSMakeRect((width - 29 * len(tools)) / 2 + index * 29, 4, 28, 24))
