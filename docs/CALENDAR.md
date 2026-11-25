# Google Calendar

Calendar uses one Google connection per local Luma profile. To exercise the development integration, enable the Google Calendar API in a Google Cloud project, configure its consent screen and test users, and create an OAuth client of type **Desktop app**. Download its JSON and select it through **Calendar > Connect Google Calendar**. Complete Google’s authorization in your browser. Keep the client JSON outside the repository. Luma stores the refresh token and client fields in the operating system’s credential vault. [Google desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app)

The default connection can list subscribed calendars and read events. Select **Allow edits to owned calendars** before connecting if you need to create, reschedule or delete events. Google may grant read access only. Luma identifies the primary account, selected calendar, event and dates before applying a write. Editing supports timed events without guests, plus deletion of editable all-day events. Daily and weekly events expand into individual occurrences. Rescheduling or deleting a selected occurrence affects that occurrence.

Select a calendar and date range, then choose **Fetch events**. The date range uses the selected calendar’s time zone, and search terms are sent to Google. You can also ask “What meetings do I have tomorrow?” in Assistant or through the orb. Event data stays in the Calendar view and is never sent to the chat model.

**Revoke and disconnect** calls Google to revoke the grant and removes the saved connection. If you need to disconnect while offline, use **Remove saved connection only** and manage the remaining grant in your Google Account.

Public distribution requires an approved Google Cloud project, configured application branding and privacy information, and sensitive-scope verification for the requested calendar scopes. Live consent and event operations need a test account under that project. [Google scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification)
