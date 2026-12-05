"""On-demand calendar connection, agenda and confirmed event changes.

Luma connects in one of three ways. This Mac's Calendar reads every account added to macOS,
Google included, and adds events, for free. Google sign-in in the browser reads and, when allowed,
changes events; it needs a Desktop OAuth client. The calendar's private iCal address gives a free,
read-only connection that the user copies from Google Calendar's settings.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QDateTime, Qt, QThread, QTimer, QTimeZone, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from luma.agenda.sources import CONNECTED_KEY, DIRECT_CREATION_KEY, SOURCE_KEY
from luma.integrations import google_oauth, ical, mac_calendar
from luma.integrations.credentials import CredentialError
from luma.integrations.google_calendar import (
    Calendar,
    CalendarError,
    Event,
    EventChange,
    EventTimes,
    GoogleCalendar,
    Stop,
)
from luma.integrations.http import NetworkError
from luma.integrations.ical import ICalCalendar
from luma.integrations.mac_calendar import MacCalendar
from luma.paths import application_settings

_CONNECTED = CONNECTED_KEY
# "google" for browser sign-in, "ical" for the calendar's private address, "mac" for this Mac's Calendar.
_SOURCE = SOURCE_KEY
Source = GoogleCalendar | ICalCalendar | MacCalendar
# 0 is today and 1 tomorrow, each as a whole calendar day.
_WINDOWS = (0, 1, 7, 30, 90)
CalendarJob = Callable[[Stop, Callable[[str], None]], "CalendarUpdate"]


def _zone(calendar: Calendar | None) -> QTimeZone:
    if calendar is None or not calendar.timezone:
        return QTimeZone.systemTimeZone()
    zone = QTimeZone(calendar.timezone.encode())
    return zone if zone.isValid() else QTimeZone.utc()


def _timestamp(value: QDateTime) -> datetime:
    if not value.isValid():
        raise CalendarError("Choose a valid date and time.")
    offset = timezone(timedelta(seconds=value.offsetFromUtc()))
    return datetime.fromtimestamp(value.toSecsSinceEpoch(), offset)


def _range(days: int, zone: QTimeZone) -> tuple[datetime, datetime]:
    now = QDateTime.currentDateTimeUtc().toTimeZone(zone)
    if days in (0, 1):
        day = now.date().addDays(days)
        return _timestamp(day.startOfDay(zone)), _timestamp(day.addDays(1).startOfDay(zone))
    return _timestamp(now), _timestamp(now.addDays(days))


def _display(value) -> str:
    return value.isoformat(sep=" ", timespec="minutes") if isinstance(value, datetime) else value.isoformat()


def _agenda_summary(events: tuple[Event, ...], now: datetime | None = None) -> tuple[str, int]:
    """Summarize an agenda as a count or the next start time today. Titles never leave the panel."""
    now = now or datetime.now().astimezone()
    upcoming = [event.start for event in events if isinstance(event.start, datetime) and event.start >= now]
    soonest = min(upcoming, default=None)
    if soonest is not None and soonest.astimezone(now.tzinfo).date() == now.date():
        local = soonest.astimezone(now.tzinfo)
        return "next-event", local.hour * 60 + local.minute
    return ("events", len(events)) if events else ("done", 0)


@dataclass(frozen=True, slots=True)
class CalendarUpdate:
    client: Source | None
    calendars: tuple[Calendar, ...] = ()
    events: tuple[Event, ...] = ()
    selected_id: str = ""
    status: str = ""
    # No sign-in client is available; the panel asks how to connect.
    choose: bool = False


class ConnectDialog(QDialog):
    """Connect without any setup through the calendar's private address, or with a client file."""

    def __init__(self, parent: QWidget, open_url: Callable[[str], None]) -> None:
        super().__init__(parent)
        self.client_file = ""
        self.use_mac = False
        layout = QVBoxLayout(self)
        self.setWindowTitle("Connect a Calendar" if mac_calendar.available() else "Connect Google Calendar")
        if mac_calendar.available():
            mac = QLabel(
                "Recommended: use this Mac's Calendar. Luma reads and adds events in every account on this Mac, "
                "including Google once it is added under System Settings › Internet Accounts. It's free."
            )
            mac.setWordWrap(True)
            layout.addWidget(mac)
            mac_row = QHBoxLayout()
            use_mac = QPushButton("Use this Mac's Calendar")
            use_mac.setDefault(True)
            use_mac.clicked.connect(self._choose_mac)
            mac_row.addWidget(use_mac)
            accounts = QPushButton("Add Google account to this Mac…")
            accounts.clicked.connect(lambda: open_url(mac_calendar.ACCOUNTS_URL))
            mac_row.addWidget(accounts)
            mac_row.addStretch()
            layout.addLayout(mac_row)
        intro = QLabel(
            "Or read Google Calendar through its private address. It's free and needs no other setup.\n\n"
            "1. Open Google Calendar's settings and sign in with your Google account.\n"
            "2. Under Settings for my calendars, choose your calendar, then Integrate calendar.\n"
            "3. Copy Secret address in iCal format and paste it below."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(intro)
        settings = QPushButton("Open Google Calendar settings")
        settings.clicked.connect(lambda: open_url(ical.SETTINGS_URL))
        layout.addWidget(settings, alignment=Qt.AlignmentFlag.AlignLeft)
        self.address = QLineEdit()
        self.address.setPlaceholderText("https://calendar.google.com/calendar/ical/…/basic.ics")
        self.address.setAccessibleName("Secret address in iCal format")
        self.address.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        layout.addWidget(self.address)
        note = QLabel("Read-only. Anyone with this address can see your events, so Luma keeps it in your "
                      "system keychain. To create or change events, sign in with a Google Cloud client file instead.")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.connect_button = buttons.addButton("Connect", QDialogButtonBox.ButtonRole.AcceptRole)
        client = buttons.addButton("Use a client file…", QDialogButtonBox.ButtonRole.ActionRole)
        client.clicked.connect(self._choose_client)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _choose_mac(self) -> None:
        self.use_mac = True
        super().accept()

    def _choose_client(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "Choose a Google Desktop OAuth client", "", "JSON (*.json)")
        if name:
            self.client_file = name
            super().accept()

    def accept(self) -> None:
        try:
            self.address.setText(ical.link_address(self.address.text()))
        except ValueError as error:
            self.error.setText(str(error))
            self.error.show()
            return
        super().accept()


class CalendarWorker(QThread):
    open_browser = Signal(str)
    updated = Signal(object)
    failed = Signal(str)
    reauthorize = Signal(str)

    def __init__(self, job: CalendarJob, parent: QWidget) -> None:
        super().__init__(parent)
        self.job = job
        self.offline = False

    def run(self) -> None:
        try:
            update = self.job(self.isInterruptionRequested, self.open_browser.emit)
            self.updated.emit(update)
        except InterruptedError:
            self.failed.emit("Request cancelled. Reload Calendar to check its current state.")
        except google_oauth.ReauthorizationRequired as error:
            self.reauthorize.emit(str(error))
        except NetworkError as error:
            self.offline = True
            self.failed.emit(str(error))
        except (CalendarError, CredentialError, google_oauth.GoogleAuthError) as error:
            self.failed.emit(str(error))
        except OSError:
            self.failed.emit("Could not open the client file or start the local sign-in listener.")


class EventEditor(QDialog):
    def __init__(self, calendar: Calendar, parent: QWidget, event: Event | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Reschedule event" if event else "New calendar event")
        self.zone = _zone(calendar)
        layout = QFormLayout(self)
        self.title = QLineEdit(event.title if event else "")
        self.title.setMaxLength(160)
        self.title.setReadOnly(event is not None)
        layout.addRow("&Title", self.title)
        now = QDateTime.currentDateTimeUtc().toTimeZone(self.zone)
        self.start = QDateTimeEdit(now.addSecs(3600))
        self.end = QDateTimeEdit(now.addSecs(5400))
        for label, field in (("&Start", self.start), ("&End", self.end)):
            field.setTimeZone(self.zone)
            field.setCalendarPopup(True)
            field.setDisplayFormat("yyyy-MM-dd HH:mm t")
            layout.addRow(label, field)
        if event and isinstance(event.start, datetime) and isinstance(event.end, datetime):
            self.start.setDateTime(QDateTime.fromSecsSinceEpoch(int(event.start.timestamp()), self.zone))
            self.end.setDateTime(QDateTime.fromSecsSinceEpoch(int(event.end.timestamp()), self.zone))
        self.recurrence = QComboBox()
        self.recurrence.addItems(["Does not repeat", "Daily", "Weekly"])
        if event is None:
            layout.addRow("&Repeat", self.recurrence)
        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        layout.addRow(self.error)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        layout.addRow(actions)

    def times(self) -> EventTimes:
        return EventTimes(
            _timestamp(self.start.dateTime()), _timestamp(self.end.dateTime()), bytes(self.zone.id().data()).decode(),
        )

    def repeat(self) -> Literal["DAILY", "WEEKLY"] | None:
        return (None, "DAILY", "WEEKLY")[self.recurrence.currentIndex()]

    def accept(self) -> None:
        try:
            self.times().payload()
            if not self.title.text().strip():
                raise CalendarError("Enter an event title.")
        except CalendarError as error:
            self.error.setText(str(error))
            return
        super().accept()


class CalendarPanel(QWidget):
    job_finished = Signal()
    activity = Signal(str, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = application_settings()
        self.worker: CalendarWorker | None = None
        self.client: Source | None = None
        self.events: tuple[Event, ...] = ()
        self.connected = self.settings.value(_CONNECTED, False, type=bool) is True
        self.needs_reconnect = False
        self._choosing = False
        self._choose_after_connect = False
        layout = QVBoxLayout(self)
        account_row = QHBoxLayout()
        self.connect_button = QPushButton("Connect Google Calendar")
        self.connect_button.clicked.connect(self._connect)
        account_row.addWidget(self.connect_button)
        self.disconnect_button = QPushButton("Disconnect…")
        self.disconnect_button.clicked.connect(self._disconnect)
        account_row.addWidget(self.disconnect_button)
        account_row.addStretch()
        layout.addLayout(account_row)
        self.edit_scope = QCheckBox("Allow edits to owned calendars")
        layout.addWidget(self.edit_scope)
        self.create_directly = QCheckBox("Add clear Calendar requests without asking again")
        self.create_directly.setChecked(self.settings.value(DIRECT_CREATION_KEY, True, type=bool) is True)
        self.create_directly.toggled.connect(lambda checked: self.settings.setValue(DIRECT_CREATION_KEY, checked))
        layout.addWidget(self.create_directly)

        self.agenda_view = QWidget()
        agenda_layout = QVBoxLayout(self.agenda_view)
        agenda_layout.setContentsMargins(0, 0, 0, 0)
        filters = QHBoxLayout()
        self.calendars = QComboBox()
        self.calendars.setAccessibleName("Google calendar")
        self.calendars.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.calendars.setMinimumContentsLength(8)
        self.calendars.currentIndexChanged.connect(self._calendar_changed)
        filters.addWidget(self.calendars, 1)
        self.days = QComboBox()
        self.days.addItems(["Today", "Tomorrow", "Next 7 days", "Next 30 days", "Next 90 days"])
        self.days.setCurrentIndex(2)
        self.days.setAccessibleName("Calendar date range")
        filters.addWidget(self.days)
        agenda_layout.addLayout(filters)
        lookup = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search events")
        self.search.setAccessibleName("Search calendar events")
        self.search.setMaxLength(150)
        self.search.returnPressed.connect(self.refresh)
        lookup.addWidget(self.search, 1)
        self.reload = QPushButton("Fetch events")
        self.reload.clicked.connect(self.refresh)
        lookup.addWidget(self.reload)
        agenda_layout.addLayout(lookup)

        self.agenda = QListWidget()
        self.agenda.setAccessibleName("Google Calendar events")
        self.agenda.currentRowChanged.connect(self._update_buttons)
        agenda_layout.addWidget(self.agenda, 1)

        actions = QHBoxLayout()
        self.add = QPushButton("New event…")
        self.edit = QPushButton("Reschedule…")
        self.remove = QPushButton("Delete event…")
        self.stop = QPushButton("Cancel")
        for button, slot in (
            (self.add, self._new_event), (self.edit, self._reschedule),
            (self.remove, self._delete),
        ):
            button.clicked.connect(slot)
            actions.addWidget(button)
        agenda_layout.addLayout(actions)
        layout.addWidget(self.agenda_view, 1)
        self.stop.clicked.connect(self.cancel)
        layout.addWidget(self.stop, alignment=Qt.AlignmentFlag.AlignLeft)
        self.status = QLabel(
            "Google Calendar connected. Select Fetch events." if self.connected
            else "Connect to see your upcoming events. Sign-in takes place in your browser."
        )
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self._update_buttons()

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def _selected_calendar(self) -> Calendar | None:
        selected = self.calendars.currentData()
        return selected if isinstance(selected, Calendar) else None

    def _selected_event(self) -> Event | None:
        row = self.agenda.currentRow()
        return self.events[row] if 0 <= row < len(self.events) else None

    def _can_write(self) -> bool:
        if isinstance(self.client, MacCalendar):
            # New events go to the default calendar chosen in Calendar's settings.
            return not self.busy
        calendar = self._selected_calendar()
        return (
            self.client is not None and self.client.can_write
            and bool(self.client.account_id) and calendar is not None and calendar.owned and not self.busy
        )

    def _update_buttons(self) -> None:
        signing_in = not self.connected or self.needs_reconnect
        self.connect_button.setText("Reconnect Google Calendar" if self.needs_reconnect else "Connect Google Calendar")
        self.connect_button.setVisible(signing_in)
        self.connect_button.setEnabled(signing_in and not self.busy)
        self.edit_scope.setVisible(signing_in)
        self.edit_scope.setEnabled(self.connect_button.isEnabled())
        self.create_directly.setVisible(self.connected)
        self.disconnect_button.setVisible(self.connected)
        self.disconnect_button.setEnabled(self.connected and not self.busy)
        self.agenda_view.setVisible(self.connected)
        self.reload.setEnabled(self.connected and not self.busy)
        self.calendars.setEnabled(not self.busy)
        self.stop.setEnabled(self.busy)
        self.stop.setVisible(self.busy)
        writable = self._can_write()
        self.add.setEnabled(writable)
        event = self._selected_event()
        self.remove.setEnabled(writable and event is not None and event.can_edit)
        self.edit.setEnabled(self.remove.isEnabled() and event is not None and isinstance(event.start, datetime))

    def _calendar_changed(self) -> None:
        self.events = ()
        self.agenda.clear()
        self._update_buttons()

    def _connect(self, client_file: str = "") -> None:
        if self.busy or (self.connected and not self.needs_reconnect):
            return
        reconnect = self.needs_reconnect
        writable = self.edit_scope.isChecked()

        def connect(stop: Stop, open_browser: Callable[[str], None]) -> CalendarUpdate:
            saved = google_oauth.saved_connection()
            if reconnect:
                # A reconnection reuses the client saved with the expired grant.
                if saved is None:
                    return CalendarUpdate(None, status="The saved connection is no longer available. Connect again.")
                client = saved.client
            elif saved is not None:
                # The vault already holds a connection, for example after preferences were reset.
                return CalendarUpdate(GoogleCalendar(saved), status="Connected. Select Fetch events.")
            elif client_file:
                client = google_oauth.DesktopClient.from_file(Path(client_file))
                google_oauth.remember_client(client)
            else:
                found = google_oauth.builtin_client()
                if found is None:
                    return CalendarUpdate(None, status="Connect to see your upcoming events.", choose=True)
                client = found
            # Google's sign-in page opens in the default browser.
            connection = google_oauth.authorize(client, writable, open_browser, stop)
            google_oauth.check_cancel(stop)
            google_oauth.save_connection(connection)
            return CalendarUpdate(GoogleCalendar(connection), status="Connected. Select Fetch events.")

        self._start(connect, "Opening Google sign-in in your browser… Select Cancel to stop waiting.")

    def _choose_connection(self) -> None:
        if self._choosing or self.connected or self.busy:
            return
        self._choosing = True
        try:
            dialog = ConnectDialog(self, self._open_browser)
            chosen = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self._choosing = False
        if not chosen:
            return
        if dialog.client_file:
            self._connect(dialog.client_file)
            return
        if dialog.use_mac:
            self._connect_mac()
            return
        address = dialog.address.text()

        def link(stop: Stop, _browser: Callable[[str], None]) -> CalendarUpdate:
            client = ICalCalendar(address)
            calendars = client.calendars(stop)
            ical.save_link(address)
            return CalendarUpdate(client, calendars, selected_id=ical.CALENDAR_ID,
                                  status="Connected, read-only. Select Fetch events.")

        self._start(link, "Checking the calendar address…")

    def _connect_mac(self) -> None:
        def link(stop: Stop, _browser: Callable[[str], None]) -> CalendarUpdate:
            client = MacCalendar()
            calendars = client.calendars(stop)
            accounts = client.accounts(stop)
            status = "Connected to this Mac's Calendar"
            status += f" · {', '.join(accounts[:4])}." if accounts else "."
            if not any("google" in name.casefold() or "gmail" in name.casefold() for name in accounts):
                status += (" To include Google Calendar, choose Connect again, then “Add Google account to this Mac”, "
                           "or add it under System Settings › Internet Accounts.")
            return CalendarUpdate(client, calendars, selected_id=mac_calendar.CALENDAR_ID_ALL, status=status)

        self._start(link, "Asking macOS for calendar access…")

    def start_connect(self) -> None:
        """Offer the ways to connect when Luma was asked about a calendar it can't reach yet.

        A question never opens a sign-in page by itself; the user chooses how to connect.
        """
        if not self.busy and not self.connected:
            QTimer.singleShot(0, self, self._choose_connection)

    def refresh(self) -> None:
        if not self.connected:
            self.status.setText("Connect Google Calendar to fetch upcoming events.")
            return
        selected = self._selected_calendar()
        days, query = _WINDOWS[self.days.currentIndex()], self.search.text()
        current = self.client

        source = self.settings.value(_SOURCE, "google", type=str)
        linked = source == "ical"

        def read(stop: Stop, _browser: Callable[[str], None]) -> CalendarUpdate:
            client = current
            if client is None and source == "mac":
                client = MacCalendar()
            elif client is None and linked:
                address = ical.saved_link()
                if address is None:
                    return CalendarUpdate(None, status="The calendar address is no longer saved. Connect again.")
                client = ICalCalendar(address)
            elif client is None:
                connection = google_oauth.saved_connection()
                if connection is None:
                    return CalendarUpdate(None, status="No saved Google connection. Connect again.")
                client = GoogleCalendar(connection)
            calendars = client.calendars(stop)
            preferred = selected.id if selected is not None else client.account_id
            calendar = next((item for item in calendars if item.id == preferred), None)
            if calendar is None and calendars:
                calendar = calendars[0]
            if calendar is None:
                return CalendarUpdate(client, calendars, status="No calendars available.")
            start, end = _range(days, _zone(calendar))
            events = client.events(calendar.id, start, end, query, stop=stop)
            return CalendarUpdate(
                client, calendars, events, calendar.id,
                f"{client.account_id or 'Google Calendar'} · {calendar.name} · {len(events)} events",
            )

        self._start(read, "Fetching calendars and events…")

    def _disconnect(self) -> None:
        if self.settings.value(_SOURCE, "google", type=str) == "mac":
            answer = QMessageBox.question(
                self, "Disconnect Calendar",
                "Stop using this Mac's Calendar in Luma? To remove access completely, turn Luma off in System "
                "Settings › Privacy & Security › Calendars.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._start(lambda _stop, _browser: CalendarUpdate(None, status="Luma no longer reads this Mac's Calendar."),
                            "Disconnecting…")
            return
        if self.settings.value(_SOURCE, "google", type=str) == "ical":
            answer = QMessageBox.question(
                self, "Disconnect Google Calendar",
                "Remove the calendar address from Luma? To stop it working everywhere, reset the secret address "
                "in Google Calendar's settings.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Yes:
                def unlink(_stop: Stop, _browser: Callable[[str], None]) -> CalendarUpdate:
                    ical.forget_link()
                    return CalendarUpdate(None, status="Calendar address removed from Luma.")

                self._start(unlink, "Disconnecting…")
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Disconnect Google Calendar")
        dialog.setText("Revoke access in Google and remove the saved connection?")
        revoke = dialog.addButton("Revoke and disconnect", QMessageBox.ButtonRole.AcceptRole)
        forget = dialog.addButton("Remove saved connection only", QMessageBox.ButtonRole.DestructiveRole)
        dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        dialog.exec()
        selected = dialog.clickedButton()
        if selected not in (revoke, forget):
            return

        def remove(_stop: Stop, _browser: Callable[[str], None]) -> CalendarUpdate:
            if selected is revoke and (connection := google_oauth.saved_connection()) is not None:
                google_oauth.disconnect(connection)
                return CalendarUpdate(None, status="Google Calendar access revoked and connection removed.")
            google_oauth.forget_connection()
            return CalendarUpdate(None, status="Saved connection removed. Manage app access in your Google Account.")

        self._start(remove, "Disconnecting…")

    def _new_event(self) -> None:
        self._prepare_change("create")

    def _reschedule(self) -> None:
        self._prepare_change("reschedule")

    def _delete(self) -> None:
        self._prepare_change("delete")

    def _prepare_change(self, action: Literal["create", "reschedule", "delete"]) -> None:
        client, calendar = self.client, self._selected_calendar()
        if isinstance(client, MacCalendar):
            if action == "create" and self._can_write():
                self._new_mac_event(client)
            return
        if not isinstance(client, GoogleCalendar) or calendar is None or not self._can_write():
            return
        event = self._selected_event() if action != "create" else None
        if action != "create" and (event is None or not event.can_edit):
            return
        times, recurrence = None, None
        if action != "delete":
            editor = EventEditor(calendar, self, event)
            if editor.exec() != QDialog.DialogCode.Accepted:
                return
            title, times, recurrence = editor.title.text().strip(), editor.times(), editor.repeat()
        elif event is not None:
            title = event.title
        else:
            return
        if action == "create" and times is not None:
            change = EventChange.new(client.account_id, calendar, title, times, recurrence)
        else:
            change = EventChange(action, client.account_id, calendar, title, times, event)
        detail = f"Account: {client.account_id}\nCalendar: {calendar.name}\nEvent: {title}"
        if event is not None:
            detail += f"\nCurrent start: {_display(event.start)}"
            if event.recurring:
                detail += "\nThis change applies to the selected occurrence."
        if times is not None:
            detail += f"\nStart: {_display(times.start)}\nEnd: {_display(times.end)}"
        if recurrence is not None:
            detail += f"\nRepeats: {recurrence.lower()}"
        confirmation = QMessageBox(self)
        confirmation.setWindowTitle(f"Confirm {action}")
        confirmation.setTextFormat(Qt.TextFormat.PlainText)
        confirmation.setText(detail)
        confirmation.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        confirmation.setDefaultButton(QMessageBox.StandardButton.No)
        if confirmation.exec() != QMessageBox.StandardButton.Yes:
            return
        calendars = tuple(self.calendars.itemData(index) for index in range(self.calendars.count()))

        def apply(stop: Stop, _browser: Callable[[str], None]) -> CalendarUpdate:
            client.apply(change, approved=True, stop=stop)
            return CalendarUpdate(client, calendars, selected_id=calendar.id, status="Event change saved. Fetch events to refresh.")

        self._start(apply, "Applying the confirmed event change…")

    def _new_mac_event(self, client: MacCalendar) -> None:
        try:
            target = client.writable_name()
        except CalendarError as error:
            self.status.setText(str(error))
            return
        editor = EventEditor(Calendar("", target, "", True, True), self)
        if editor.exec() != QDialog.DialogCode.Accepted:
            return
        title, times, recurrence = editor.title.text().strip(), editor.times(), editor.repeat()
        detail = f"Calendar: {target}\nEvent: {title}\nStart: {_display(times.start)}\nEnd: {_display(times.end)}"
        if recurrence is not None:
            detail += f"\nRepeats: {recurrence.lower()}"
        confirmation = QMessageBox(self)
        confirmation.setWindowTitle("Confirm create")
        confirmation.setTextFormat(Qt.TextFormat.PlainText)
        confirmation.setText(detail)
        confirmation.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        confirmation.setDefaultButton(QMessageBox.StandardButton.No)
        if confirmation.exec() != QMessageBox.StandardButton.Yes:
            return
        calendars = tuple(self.calendars.itemData(index) for index in range(self.calendars.count()))
        selected = self._selected_calendar()

        def apply(stop: Stop, _browser: Callable[[str], None]) -> CalendarUpdate:
            client.add(title, times.start, times.end, all_day=False, repeat=recurrence, stop=stop)
            return CalendarUpdate(client, calendars, selected_id=selected.id if selected else "",
                                  status="Event added. Fetch events to refresh.")

        self._start(apply, "Adding the event…")

    def _start(self, job: CalendarJob, status: str) -> None:
        if self.busy:
            return
        worker = CalendarWorker(job, self)
        self.worker = worker
        self.status.setText(status)
        worker.open_browser.connect(self._open_browser)
        worker.updated.connect(self._show_update)
        worker.failed.connect(self.status.setText)
        worker.failed.connect(lambda _message: self.activity.emit("offline" if worker.offline else "error", 0))
        self.activity.emit("calendar", 0)
        worker.reauthorize.connect(self._reauthorization_required)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        self._update_buttons()
        worker.start()

    def _open_browser(self, url: str) -> None:
        if not QDesktopServices.openUrl(QUrl(url)):
            self.cancel()
            self.status.setText("Could not open your browser. Check your default browser and try again.")

    def _reauthorization_required(self, message: str) -> None:
        self.needs_reconnect = True
        self.edit_scope.setChecked(self.client is not None and self.client.can_write)
        self.status.setText(message)

    def _show_update(self, update: CalendarUpdate) -> None:
        if update.choose:
            self.status.setText(update.status)
            self._choose_after_connect = True
            return
        self.client = update.client
        self.connected = update.client is not None
        self.needs_reconnect = False
        self.settings.setValue(_CONNECTED, self.connected)
        if update.client is not None:
            kind = "ical" if isinstance(update.client, ICalCalendar) else "mac" if isinstance(update.client, MacCalendar) else "google"
            self.settings.setValue(_SOURCE, kind)
        self.calendars.blockSignals(True)
        self.calendars.clear()
        for calendar in update.calendars:
            self.calendars.addItem(calendar.name, calendar)
            if calendar.id == update.selected_id:
                self.calendars.setCurrentIndex(self.calendars.count() - 1)
        self.calendars.blockSignals(False)
        self.events = update.events
        self.agenda.clear()
        for event in update.events:
            self.agenda.addItem(f"{_display(event.start)}  ·  {event.title}")
        self.status.setText(update.status)
        self.activity.emit(*_agenda_summary(update.events))

    def cancel(self) -> None:
        if self.worker is not None:
            self.worker.requestInterruption()
            self.stop.setEnabled(False)
            self.status.setText("Cancelling…")

    def _finished(self) -> None:
        self.worker = None
        self._update_buttons()
        if self._choose_after_connect:
            self._choose_after_connect = False
            QTimer.singleShot(0, self, self._choose_connection)
        self.job_finished.emit()
