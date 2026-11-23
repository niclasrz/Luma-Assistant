# Offline conversations

The command center stores conversations automatically in a per-user SQLite file under Luma Assistant's independent application-data directory.

The assistant chat uses the existing local model backend only when a message is sent. It does not upload chat content or call cloud providers. If no local model is installed, the UI reports a model setup error. Local chat does not currently browse the web or claim to provide live data; queries for current or live figures are explicitly marked as unverified.

Current controls: create a conversation, select history, delete a conversation, and view previous messages. Long-term memory, export, model profiles, sourced web retrieval, and provider selection are later milestones.

Cancel keeps the saved question and discards the unfinished reply. Luma waits for the current local model operation to finish before starting another request or completing shutdown.

Automatic history storage is separate from the original Luma database. No V1 data migration occurs.
