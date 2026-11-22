# Development roadmap

Luma Assistant is being developed as a free, local-first desktop assistant for macOS and Windows. The application will remain private until the first release is suitable for public use.

## Architecture decisions

- Reuse the original application rather than rewriting it from scratch.
- Keep the existing `luma` Python package while incrementally refactoring components.
- PySide6 interface: existing orb plus an expandable command center.
- Deterministic commands first; local model planning for complex requests.
- Cloud model providers and online integrations are optional and explicitly enabled.
- All actions pass validation and scoped authorization checks.
- Trusted automations may run within an approved, revocable scope.
- Store conversations and preferences locally by default; do not add telemetry without explicit user consent.
- Preserve the original Luma repository and its history, collaborators, and files.

## Milestones

1. **Independent baseline:** import the cross-platform source, separate application identity and runtime data, verify baseline tests, and establish packaging.
2. **Execution engine:** action registry, typed request/result objects, unified validation, structured permissions.
3. **Command center and voice:** expandable chat interface, reliable microphone/wake-word lifecycle, text-to-speech, interaction history.
4. **Intelligence and memory:** conversations, user-controlled memory, local providers and optional cloud models.
5. **Desktop and files:** file content retrieval, safe file edits, application control, platform-specific actions.
6. **Automations and integrations:** durable scheduling, workflow grants, external APIs, execution history.
7. **Public beta:** privacy/security review, dependency and model licence review, macOS notarization and Windows distribution, release documentation.

## Milestone 1 acceptance criteria

- V1's storage, settings, models, and database are not modified or implicitly migrated.
- The copied project builds and its applicable tests pass on Windows.
- macOS startup, platform adapters, and packaging receive separate verification.
- The README and instructions make development status and limitations clear.
- No local development instruction files, user logs, databases, credentials, or large sample documents are committed.

No public release should be labelled ready until hardware-dependent microphone and model setup behavior is tested on both supported operating systems.
