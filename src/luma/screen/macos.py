"""ScreenCaptureKit picker and Vision OCR for Apple Silicon macOS."""

from functools import cache
from importlib import import_module
from io import BytesIO
from os import getpid

from PIL import Image

from luma.screen import CaptureResult, ScreenError, dimensions, open_image, png_bytes


def front_window() -> tuple[int, int] | None:
    """Resolve a visible external window using only owner and window identifiers."""
    quartz = import_module("Quartz")
    workspace = import_module("AppKit").NSWorkspace.sharedWorkspace()
    active = workspace.frontmostApplication()
    if active is None or not screen_unlocked(quartz):
        return None
    pid = int(active.processIdentifier())
    for window in quartz.CGWindowListCopyWindowInfo(
        quartz.kCGWindowListOptionOnScreenOnly | quartz.kCGWindowListExcludeDesktopElements, 0,
    ) or ():
        owner = int(window.get(quartz.kCGWindowOwnerPID, 0))
        bounds = window.get(quartz.kCGWindowBounds, {})
        if (owner in (0, getpid()) or window.get(quartz.kCGWindowLayer, -1) != 0
                or bounds.get("Width", 0) < 150 or bounds.get("Height", 0) < 100):
            continue
        if pid != getpid() and owner != pid:
            continue
        identifier = int(window.get(quartz.kCGWindowNumber, 0))
        if identifier:
            return owner, identifier
    return None


def screen_unlocked(quartz) -> bool:
    session = quartz.CGSessionCopyCurrentDictionary()
    return bool(session and session.get(quartz.kCGSessionOnConsoleKey) and not session.get("CGSSessionScreenIsLocked"))


@cache
def _observer_class():
    objc = import_module("objc")
    foundation = import_module("Foundation")
    kit = import_module("ScreenCaptureKit")
    protocol = getattr(kit, "SCContentSharingPickerObserver", None) or objc.protocolNamed("SCContentSharingPickerObserver")

    class LumaScreenPickerObserver(  # pyright: ignore[reportGeneralTypeIssues]
        foundation.NSObject, protocols=[protocol],  # pyright: ignore[reportCallIssue]
    ):
        def contentSharingPicker_didCancelForStream_(self, _picker, _stream):
            self.owner.finish(None, "Screen selection cancelled.")

        def contentSharingPicker_didUpdateWithFilter_forStream_(self, _picker, source, _stream):
            self.owner.snapshot(source)

        def contentSharingPickerStartDidFailWithError_(self, _error):
            self.owner.finish(None, "Screen access is unavailable. Check Screen Recording in Privacy & Security.")

    return LumaScreenPickerObserver


class MacCapture:
    def __init__(self, callback: CaptureResult, target: tuple[int, int] | None = None) -> None:
        self.kit = import_module("ScreenCaptureKit")
        self.quartz = import_module("Quartz")
        self.foundation = import_module("Foundation")
        self.callback: CaptureResult | None = callback
        self.started = False
        self.picker = None
        self.observer = None
        if not screen_unlocked(self.quartz):
            raise ScreenError("Unlock the Mac before capturing a screen.")
        if target is not None:
            if not self.quartz.CGPreflightScreenCaptureAccess():
                raise ScreenError("Allow Screen Recording in Privacy & Security, or use Choose screen source.")
            self.kit.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                True, True, lambda content, error: self._find_window(target, content, error),
            )
            return
        self.picker = self.kit.SCContentSharingPicker.sharedPicker()
        self.observer = _observer_class().alloc().init()
        self.observer.owner = self
        config = self.kit.SCContentSharingPickerConfiguration.alloc().init()
        config.setAllowedPickerModes_(
            self.kit.SCContentSharingPickerModeSingleDisplay | self.kit.SCContentSharingPickerModeSingleWindow,
        )
        config.setAllowsChangingSelectedContent_(False)
        # The picker can exclude Luma as a source. Opacity handles Luma's own
        # overlay during the one-frame display capture.
        config.setExcludedBundleIDs_(self.foundation.NSArray.arrayWithObject_("com.niclasrz.lumaassistant"))
        self.picker.setDefaultConfiguration_(config)
        self.picker.addObserver_(self.observer)
        try:
            self.picker.setActive_(True)
            self.picker.present()
        except (RuntimeError, TypeError, AttributeError):
            self.cancel()
            raise

    def cancel(self) -> None:
        self.callback = None
        if self.picker is not None:
            if self.observer is not None:
                self.picker.removeObserver_(self.observer)
                self.observer = None
            self.picker.setActive_(False)

    def _find_window(self, target: tuple[int, int], content, error) -> None:
        if self.callback is None:
            return
        if content is not None and error is None and screen_unlocked(self.quartz):
            pid, identifier = target
            for window in content.windows() or ():
                owner = window.owningApplication()
                if int(window.windowID()) == identifier and owner is not None and int(owner.processID()) == pid:
                    source = self.kit.SCContentFilter.alloc().initWithDesktopIndependentWindow_(window)
                    self.snapshot(source, fallback=window.frame())
                    return
        self.finish(None, "The active window is no longer available. Use Choose screen source.")

    def finish(self, image: Image.Image | None, error: str = "") -> None:
        if self.callback is not None:
            self.callback(image, error)
        elif image is not None:
            image.close()

    def _display_scale(self, rect) -> float:
        quartz = self.quartz
        midpoint = (rect.origin.x + rect.size.width / 2, rect.origin.y + rect.size.height / 2)
        error, displays, _ = quartz.CGGetDisplaysWithPoint(midpoint, 1, None, None)
        if error == 0 and displays:
            mode = quartz.CGDisplayCopyDisplayMode(displays[0])
            if mode is not None and (width := quartz.CGDisplayModeGetWidth(mode)) > 0:
                return quartz.CGDisplayModeGetPixelWidth(mode) / width
        return 1

    def snapshot(self, source, *, fallback=None) -> None:
        if self.started or self.callback is None:
            return
        self.started = True
        try:
            rect, scale = source.contentRect(), source.pointPixelScale()
            if fallback is not None and (rect.size.width <= 0 or rect.size.height <= 0):
                rect = fallback
            if scale < 1:
                scale = self._display_scale(rect)
            width, height = round(rect.size.width * scale), round(rect.size.height * scale)
            dimensions(width, height)
            config = self.kit.SCStreamConfiguration.alloc().init()
            config.setWidth_(width)
            config.setHeight_(height)
            config.setShowsCursor_(False)
            config.setCapturesAudio_(False)
            self.kit.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
                source, config, self._snapshot_done,
            )
        except ScreenError as error:
            self.finish(None, str(error))
        except (RuntimeError, TypeError, AttributeError, ValueError):
            self.finish(None, "This screen source could not be captured.")

    def _snapshot_done(self, image, error) -> None:
        if self.callback is None:
            return
        if image is None or error is not None:
            self.finish(None, "Screen capture failed. Check screen access and select the source again.")
            return
        try:
            quartz = self.quartz
            dimensions(quartz.CGImageGetWidth(image), quartz.CGImageGetHeight(image))
            data = self.foundation.NSMutableData.data()
            destination = quartz.CGImageDestinationCreateWithData(data, "public.png", 1, None)
            if destination is None:
                raise ScreenError("The captured image could not be decoded.")
            quartz.CGImageDestinationAddImage(destination, image, None)
            if not quartz.CGImageDestinationFinalize(destination):
                raise ScreenError("The captured image could not be decoded.")
            with BytesIO(bytes(data)) as stream:
                captured = open_image(stream)
        except (ScreenError, RuntimeError, TypeError, ValueError):
            self.finish(None, "The captured image could not be decoded.")
        else:
            self.finish(captured)


def recognize(image: Image.Image, language: str) -> str:
    kit = import_module("Vision")
    foundation = import_module("Foundation")
    objc = import_module("objc")
    quartz = import_module("Quartz")
    tags = {"en": ["en-US"], "de": ["de-DE"], "en-de": ["en-US", "de-DE"]}
    with objc.autorelease_pool():
        encoded = png_bytes(image)
        data = foundation.NSData.dataWithBytes_length_(encoded, len(encoded))
        source = quartz.CGImageSourceCreateWithData(data, None)
        frame = quartz.CGImageSourceCreateImageAtIndex(source, 0, None) if source is not None else None
        if frame is None:
            raise ScreenError("Apple Vision could not decode the screenshot.")
        # Retry a failed accurate pass with the fast recognizer. The bilingual
        # fast pass also avoids stalls starting the two-language accurate model.
        fast = kit.VNRequestTextRecognitionLevelFast
        levels = (fast,) if language == "en-de" else (kit.VNRequestTextRecognitionLevelAccurate, fast)
        languages = foundation.NSArray.arrayWithArray_(tags[language])
        request = None
        supported_on_device = False
        for level in levels:
            candidate = kit.VNRecognizeTextRequest.alloc().init()
            candidate.setRecognitionLevel_(level)
            candidate.setUsesLanguageCorrection_(False)
            supported, _ = candidate.supportedRecognitionLanguagesAndReturnError_(None)
            if not supported or any(tag not in supported for tag in tags[language]):
                continue
            supported_on_device = True
            candidate.setRecognitionLanguages_(languages)
            handler = kit.VNImageRequestHandler.alloc().initWithCGImage_options_(frame, foundation.NSDictionary.dictionary())
            success, _ = handler.performRequests_error_(foundation.NSArray.arrayWithObject_(candidate), None)
            if success:
                request = candidate
                break
        if request is None:
            raise ScreenError("Apple Vision could not read this image." if supported_on_device else
                              "Apple Vision does not have all selected OCR languages.")
        lines = []
        for observation in request.results() or ():
            best = observation.topCandidates_(1)
            if best:
                lines.append(str(best[0].string()))
        return "\n".join(lines)
