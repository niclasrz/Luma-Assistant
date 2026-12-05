# Local workflows

Use the Assistant input to manage local schedules. Enter `Remind me tomorrow at 5 PM to review my documents` to preview a one-time reminder before approving it. Reminders use your local time and may also use 24-hour notation.

- `Show my scheduled tasks` lists saved tasks and their status.
- `Inspect scheduled task review my documents` shows the actions and the latest result for that task.
- `Show what Luma executed today` shows today's latest activity.
- `Cancel my reminder` cancels a single pending reminder after confirmation. When several are pending, use `Cancel scheduled task` followed by its exact name.
- `Disable all scheduled tasks` previews a bulk revocation. Revocation preserves history, prevents future runs, and stops an active workflow at the next permission check.

Luma checks for due workflows while the desktop app is running, including when the command center is closed. If Luma has been closed when a workflow was due, it can run the missed occurrence when reopened within the grant period. One-time reminders expire a day after their due time. Previously approved calculator and file-search workflows retain their schedules and expiry. Repeating schedules advance from the latest run. Luma retains up to 50 executions per workflow locally.

Workflows use a fixed set of local tools and run one at a time. Definitions, permissions and results remain in the local application data directory. Search results can include approved filenames and paths.
