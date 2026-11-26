# Development roadmap

Luma Assistant is being developed as a free, local-first desktop assistant for macOS and Windows. The application will remain private until the first release is suitable for public use.

## Architecture decisions

- Build on the imported application and refactor it incrementally.
- Keep the existing `luma` Python package while incrementally refactoring components.
- Preserve the PySide6 orb and its animation. Anchor the desktop panel to the orb.
- Run deterministic commands directly and use local model planning for complex requests.
- Cloud model providers and online integrations are optional and explicitly enabled.
- All actions pass validation and scoped authorization checks.
- Trusted automations may run within an approved, revocable scope. Outbound communications require confirmation before sending.
- Store conversations and preferences locally by default. Telemetry requires explicit consent.
- Preserve the original Luma repository and its history, collaborators, and files.

## Milestones

1. **M1 — Complete cross-platform baseline.** Verify the imported application on macOS and Windows, fix reproducible failures, verify storage isolation, and validate local packaging.
2. **M2 — Execution engine.** Introduce typed action requests and results, a capability registry, validation, and permission checks while retaining existing commands.
3. **M3 — Command center and UI.** Build a compact panel anchored to the orb with manual sizing, grouped tools, native materials, and automatic accessibility settings.
4. **M4 — AI and conversation foundation.** Add local chat, measured Light, Balanced, and Quality model profiles, contextual conversations, saved history, and opt-in automatic web retrieval with source citations.
5. **M5 — Voice improvements.** Verify reliable English and German voice commands, both wake phrases, local transcription, text responses, and interruption. Measure the full interval from spoken input to the completed response.
6. **M6 — Integrated image converter.** Add drag-and-drop, previews, batch conversion, and local export. Preserve originals by default and verify user-specified size caps in decimal bytes.
7. **M7 — Additional conversion tools.** Add local PDF, document, audio, and video conversion modules in separately tested increments.
8. **M8 — Memory, calendar and desktop control.** Add user-managed long-term memory, Google Calendar via desktop OAuth with scoped access, confirmed calendar changes where appropriate, and platform-specific desktop actions.
9. **M9 — Automations and optional cloud AI.** Add revocable workflow scopes, persistent scheduling, integration management, and optional OpenAI and Anthropic providers with user-supplied credentials stored in the OS credential store.
10. **M10 — Public release readiness.** Complete privacy, security, licensing, signing, and installation checks. Verify DNS, TLS, hosting, and OAuth prerequisites for the website and integrations. Publish the website and versioned downloads after release approval.

## Development checkpoint

- **M3 and M4** have an orb-connected desktop panel with manual resizing, Geist typography, four destinations, keyboard navigation, macOS Liquid Glass, Windows Desktop Acrylic where supported, a Qt fallback, and compact voice responses. Local streaming chat includes model profiles, storage selection and removal, history search and export. Opt-in citations cover population, currency, Python releases, NASA technology updates and Swiss federal press releases. Physical multi-monitor and screen-reader acceptance, broader live retrieval, and 8 GB acceptance remain open.
- **M5** has push-to-talk, English and German input selection, cancellation, text responses, and optional sounds. Hands-free follow-ups and physical microphone acceptance on both platforms remain open.
- Chat and voice share a local calculator for fractions, powers, percentages, roots, trigonometry, linear equations, rectangular area, perimeter and volume, and length, area and volume unit conversions. Append “show steps” or “mit Rechenweg” for the calculation steps.
- **M6 and M7** have image previews, static raster export with optional size and resolution controls, safe SVG import, HEIC and HEIF conversion with available local codecs, PDF page-to-PNG and image-to-PDF conversion, PDF and DOCX text extraction, PDF optimization and embedded-image extraction with local utilities, and audio and video conversion with installed FFmpeg. Animated-image conversion and layout-preserving office conversion remain open.
- **M8** has conversation retention, local conversation backup and restore, opt-in local memory, indexed file search and local summaries, confirmed indexed file renames, and a Google Calendar agenda with confirmed event changes. Live OAuth acceptance, advanced voice event commands, moving files and window control remain open.
- **M9** has optional OpenAI and Anthropic requests with native credentials and per-message approval. The Assistant can create a one-time reminder, inspect schedules and recent activity, and revoke confirmed grants. Existing calculator and indexed-file workflows retain their permissions and schedules. Live provider acceptance, recurring schedule creation through commands, and additional workflow tools remain open.

## Milestone 1 acceptance criteria

- Verify independent application identity, settings, databases, models, caches, and logs without migrating V1 data.
- Verify the same source revision with applicable tests on macOS and Windows, static checks, and platform-specific package smoke tests.
- Exercise device-dependent startup, shutdown, microphone permissions, speech recognition, wake words, and model setup where hardware is available. Record gaps explicitly.
- Record startup time, idle CPU and memory, and speech-to-response latency with the test hardware and conditions. Validate the 8 GB target on actual 8 GB hardware.
- Keep the development status and attribution accurate. Exclude local agent instructions, credentials, user data, model caches, and generated outputs from Git.

Hardware-dependent microphone and model setup checks on both operating systems remain part of release acceptance.

See [Private preview and release checks](RELEASE_READINESS.md) for signing, licensing and public-release prerequisites.
