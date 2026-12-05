# Calendar

Luma answers questions about your calendar and adds events you approve. It connects in one of three ways, all free.

| | This Mac's Calendar | Private calendar address | Google sign-in |
|---|---|---|---|
| Setup | macOS asks once for calendar access | None | A Google Cloud OAuth client of type **Desktop app**, created once |
| Reads events | Every account in Calendar, Google included once it is added to macOS | One Google calendar per address | Every calendar shown in Google Calendar |
| Adds events | Yes, to Calendar's default calendar for new events | Opens Google Calendar's new-event page, filled in; you select Save there | Yes, when **Allow edits to owned calendars** is selected |
| Stored by Luma | Nothing; macOS keeps the access | The calendar address, in the system keychain | The refresh token and the client ID and secret, in the system keychain |

Select **Calendar → Connect Google Calendar**. When this build includes a sign-in client, or you chose one before, Google's sign-in page opens in your default browser right away. Otherwise Luma asks how to connect.

If you ask Luma about your calendar before connecting, Calendar opens with the same choices. A question never opens a sign-in page by itself.

## Ask Luma

Speak or type, in English or German:

| Ask | Luma answers |
|---|---|
| “What's up today?”, “What do I have tomorrow?”, “What's on Friday?” | The day's events, all-day events first, and what is next |
| “How does my week look?”, “What's on next week?”, “This weekend?” | One line per day |
| “Organize my week”, “Plan my day” | The same, plus overlaps, stretches without a break, the busiest day and the longest free time |
| “Am I free tomorrow at 3?”, “When am I free on Friday?” | Yes or no with what is in the way, or the free stretches between 09:00 and 18:00 |
| “What's next?”, “When is my next meeting?” | The event under way and the next one |
| “And tomorrow?”, “What about Friday?” | The same question for another day, within two minutes |

Try “Add dentist tomorrow at 3 pm”, “Create a meeting with Alex on Friday at 10 for one hour”, “Block two hours tomorrow morning for studying”, or “Trag Zahnarzt morgen um 15 Uhr ein”. A timed event defaults to one hour if you omit a duration. A block with a time of day and a duration starts at the beginning of that period. For example, two hours tomorrow morning means 09:00–11:00 in your local time zone.

With a writable calendar connected, Luma can immediately save a clear request typed into the Assistant or spoken after you click the orb or start push-to-talk. Wake-word requests need confirmation. Change this under **Calendar → Add clear Calendar requests without asking again**. The Calendar tab still requires approval to edit or delete existing events. In “Meeting with Alex”, Alex is part of the event title. Luma leaves invitations to the calendar provider.

Luma asks for missing details or confirmation when a request is ambiguous, recurring or asks about invitations. The Dynamic Island or a dialog shows the proposed title, time and calendar. With a read-only calendar address, Luma opens a draft in Google Calendar for you to save there. After a successful write, **Undo** is available in the result and, when enabled, in the Dynamic Island. It removes the specific event Luma created.

You can also answer in words, spoken or typed:

| Island asks | Say or type |
|---|---|
| **Add to Calendar?** | “Yes”, “Add it”, “Go ahead”, “Ja”, “Ja bitte”, “Trag es ein” to add; “No”, “Cancel”, “Never mind”, “Nein”, “Abbrechen” to cancel |
| **Added to Calendar** | “Undo”, “Remove it”, “Rückgängig” within the ten seconds |

When a recording you started needs confirmation, Luma listens for about six seconds after asking. The orb shows when it is listening. Silence or anything other than an answer ends listening, and the question stays in the island. Choosing a button or pressing the voice shortcut again ends the reply window. Typed and wake-word requests keep the microphone closed while awaiting confirmation.

An answer counts only as your next request. If you ask something else first, answer with the island's buttons. A bare “okay” or “thank you” never answers, because speech recognition can produce them from background sound.

## Use this Mac's Calendar

1. In the connect window, select **Use this Mac's Calendar** and allow access when macOS asks.
2. To include Google Calendar, select **Add Google account to this Mac…**, or open **System Settings › Internet Accounts**, add your Google account and turn on Calendars. Events then sync both ways through macOS.

New events go to the calendar chosen under **Calendar › Settings › General › Default calendar**. To stop Luma reading your calendars, select **Disconnect…** in Luma, or turn Luma off under **System Settings › Privacy & Security › Calendars**.

## Connect with the private calendar address

1. In the connect window, select **Open Google Calendar settings**. The page opens in your browser; sign in with the Google account that owns the calendar.
2. Under **Settings for my calendars**, choose the calendar, then **Integrate calendar**.
3. Copy **Secret address in iCal format**, paste it into Luma and select **Connect**.

Luma accepts only `https://calendar.google.com/calendar/ical/…/basic.ics` addresses and keeps the address in macOS Keychain or Windows Credential Manager. Anyone with the address can read the calendar, so Luma never logs or displays it. Luma downloads the feed when you fetch events and expands repeating events on this computer, including removed and moved occurrences. Searching filters titles locally; no search terms are sent to Google.

To disconnect, select **Disconnect…** and confirm. To stop the address working everywhere, choose **Reset** next to the secret address in Google Calendar's settings.

## Connect with Google sign-in

Sign-in needs an OAuth client from a Google Cloud project that you control. [Google desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app)

1. In the [Google Cloud console](https://console.cloud.google.com/), create or select a project.
2. Under **APIs & Services → Library**, enable the **Google Calendar API**.
3. Under **Google Auth Platform**, complete **Branding** with an app name and support email. Under **Audience**, choose **External** and keep the publishing status **Testing**. Add every Google account that will sign in as a **test user**.
4. Under **Data Access**, add the scopes `https://www.googleapis.com/auth/calendar.calendarlist.readonly` and `https://www.googleapis.com/auth/calendar.events.readonly`. Add `https://www.googleapis.com/auth/calendar.events.owned` only if you want to create, reschedule or delete events.
5. Under **Clients**, create a client of type **Desktop app** and download its JSON file. Keep the file outside the repository.

Then use the client in one of these ways:

- **Bundle it with your build.** Save the file as `src/luma/config/google_oauth_client.json` before running `scripts/release/build.sh`. The path is ignored by Git. **Connect Google Calendar** then opens Google's sign-in page directly.
- **Choose it once.** In the connect window, select **Use a client file…**. Luma keeps the client ID and secret in the system keychain, so later connections open the sign-in page directly.
- **For a source run**, set `LUMA_GOOGLE_OAUTH_CLIENT_FILE` to the file before launching Luma. Apps opened from Finder or the Start menu do not inherit shell variables.

Complete sign-in in the browser within 10 minutes. While Testing is active, Google notes that it has not verified the app; continue only for your own project. Select **Cancel** in Calendar to stop waiting.

Sign-in uses PKCE and a random state value. The browser returns to a listener on `127.0.0.1` with a random port. The listener accepts one matching request and closes. Luma stores the refresh token with the client ID and secret in the system keychain and never logs them.

## Agenda and changes

The sign-in connection can list subscribed calendars and read events. Google may grant read access only. Luma identifies the primary account, selected calendar, event and dates before applying a write. Editing supports timed events without guests, plus deletion of editable all-day events. Daily and weekly events expand into individual occurrences. Rescheduling or deleting a selected occurrence affects that occurrence.

Select a calendar and date range, then choose **Fetch events**. The date range uses the selected calendar's time zone. With sign-in, search terms are sent to Google. You can also ask "What meetings do I have tomorrow?" in Assistant or through the orb. Luma writes those answers itself, without the chat model. They are kept in your conversation history on this computer like other answers, so the on-device model can see them later in the same conversation. Event details are never included in web searches.

## Reconnect and disconnect

If Google rejects the saved grant, Calendar shows **Reconnect Google Calendar**. This happens after access is revoked in your Google Account, after some security changes, and every seven days while the project's publishing status is Testing with external users. Reconnecting signs in again with the saved client; you do not need the JSON file.

For a sign-in connection, **Disconnect…** offers **Revoke and disconnect**, which revokes the grant at Google and removes the saved connection. If you are offline, choose **Remove saved connection only** and manage the remaining grant in your Google Account.

## Troubleshooting

- **Could not download your calendar**: check the connection. If you reset the secret address in Google Calendar, connect again with the new address.
- **Google returned something other than a calendar**: the address is for a different page. Copy **Secret address in iCal format**, not the public address or the embed code.
- **Access blocked** or **Error 403: access_denied** in the browser: add the account as a test user under **Audience**, or check that the client belongs to the project you configured.
- The browser cannot reach `127.0.0.1` after sign-in: the 10-minute window ended or the request was cancelled. Connect again.
- **Google denied access or the selected calendar or event no longer exists**: enable the Google Calendar API in the same project, then fetch again.
- **Approve access to your calendar list and events to continue**: Google's consent screen lets you clear individual permissions. Connect again and keep both read permissions selected.
- **Choose a valid Google OAuth Desktop app client JSON file**: the file is for a different client type, such as a web application. Create a **Desktop app** client.

Public distribution of a bundled client requires an approved Google Cloud project, configured application branding and privacy information, and sensitive-scope verification for the requested calendar scopes. [Google scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification)
