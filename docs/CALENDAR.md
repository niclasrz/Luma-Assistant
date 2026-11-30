# Google Calendar

Calendar uses one Google connection per local Luma profile. Luma does not include a Google OAuth client. Each installation needs an OAuth client of type **Desktop app** from a Google Cloud project that you control. [Google desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app)

## Set up a Google Cloud project

1. In the [Google Cloud console](https://console.cloud.google.com/), create or select a project.
2. Under **APIs & Services → Library**, enable the **Google Calendar API**.
3. Under **Google Auth Platform**, complete **Branding** with an app name and support email. Under **Audience**, choose **External** and keep the publishing status **Testing**. Add every Google account that will sign in as a **test user**.
4. Under **Data Access**, add the scopes `https://www.googleapis.com/auth/calendar.calendarlist.readonly` and `https://www.googleapis.com/auth/calendar.events.readonly`. Add `https://www.googleapis.com/auth/calendar.events.owned` only if you want to create, reschedule or delete events.
5. Under **Clients**, create a client of type **Desktop app** and download its JSON file. Keep the file outside the repository.

## Connect

Open **Calendar → Connect Google Calendar** and choose the client JSON file. Select **Allow edits to owned calendars** first if you need event changes. For a source run, you can instead set `LUMA_GOOGLE_OAUTH_CLIENT_FILE` to the file before launching Luma. Apps opened from Finder or the Start menu do not inherit shell variables.

Luma opens Google's sign-in page in your default browser. Complete sign-in there within 10 minutes. While Testing is active, Google notes that it has not verified the app; continue only for your own project. Select **Cancel** in Calendar to stop waiting.

Sign-in uses PKCE and a random state value. The browser returns to a listener on `127.0.0.1` with a random port. The listener accepts one matching request and closes. Luma stores the refresh token with the client ID and secret in macOS Keychain or Windows Credential Manager and never logs them. It does not copy the JSON file.

## Agenda and changes

The default connection can list subscribed calendars and read events. Google may grant read access only. Luma identifies the primary account, selected calendar, event and dates before applying a write. Editing supports timed events without guests, plus deletion of editable all-day events. Daily and weekly events expand into individual occurrences. Rescheduling or deleting a selected occurrence affects that occurrence.

Select a calendar and date range, then choose **Fetch events**. The date range uses the selected calendar's time zone, and search terms are sent to Google. You can also ask "What meetings do I have tomorrow?" in Assistant or through the orb. Event data stays in the Calendar view and is never sent to the chat model.

## Reconnect and disconnect

If Google rejects the saved grant, Calendar shows **Reconnect Google Calendar**. This happens after access is revoked in your Google Account, after some security changes, and every seven days while the project's publishing status is Testing with external users. Reconnecting signs in again with the saved client; you do not need the JSON file.

**Disconnect…** offers **Revoke and disconnect**, which revokes the grant at Google and removes the saved connection. If you are offline, choose **Remove saved connection only** and manage the remaining grant in your Google Account.

## Troubleshooting

- **Access blocked** or **Error 403: access_denied** in the browser: add the account as a test user under **Audience**, or check that the client belongs to the project you configured.
- The browser cannot reach `127.0.0.1` after sign-in: the 10-minute window ended or the request was cancelled. Connect again.
- **Google denied access or the selected calendar or event no longer exists**: enable the Google Calendar API in the same project, then fetch again.
- **Approve access to your calendar list and events to continue**: Google's consent screen lets you clear individual permissions. Connect again and keep both read permissions selected.
- **Choose a valid Google OAuth Desktop app client JSON file**: the file is for a different client type, such as a web application. Create a **Desktop app** client.

Public distribution requires an approved Google Cloud project, configured application branding and privacy information, and sensitive-scope verification for the requested calendar scopes. [Google scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification)
