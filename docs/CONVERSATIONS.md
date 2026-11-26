# Offline conversations

The command center stores conversations automatically in a per-user SQLite file under Luma Assistant's independent application-data directory.

Chat loads the local model on the first question that needs it. Consecutive chat and command requests share one resident model. After two minutes of inactivity, Luma releases it. Chat streams replies and includes completed recent exchanges as separate user and assistant turns. Luma removes the oldest exchanges when the model's context fills up.

Basic arithmetic uses the built-in calculator. Chat keeps its content on this computer. When no model is installed, Luma points to Model Setup.

Model Setup offers Light (Qwen 0.5B), Balanced (1.5B), and Quality (3B). The first use defaults to Balanced and can reuse a compatible model already installed. Light uses a smaller context window. Quality requires at least 12 GiB of detected RAM in Luma and falls back to an installed Balanced or Light model when resources or weights are unavailable. The 3B weights use the Qwen Research license and are downloaded only after explicit confirmation.

The same profiles use Apple Silicon MLX weights on macOS and GGUF weights with the optional Windows local AI runtime. Model Setup shows the download size, license links and model cache location. Choose a context limit there to trade recent history for memory use.

Choose **Change chat storage** to use a Luma-managed subfolder on another drive or directory. Existing weights stay in their previous location. **Use default** returns to Luma's application-data directory. **Remove chat model** removes the confirmed chat download in the current location. Speech and wake-word models stay in the application-data directory.

Search matches conversation titles and message text locally. Select a conversation to export its full transcript and source links to a text file or to delete it with confirmation. In **Privacy**, keep conversations until manual deletion or remove them after 30, 90 or 365 days of inactivity. Luma applies the retention rule when you open the command center and hourly while it is open. You can also clear all conversation history there.

In **Privacy**, use **Back up history** to save conversations, messages, dates and source links to a readable `.jsonl` file up to 32 MB. Store it somewhere private. **Restore** adds conversations from that file and skips conversations already present. Your current retention setting still applies to restored history. Memory notes, settings and account credentials live outside the backup.

**Privacy** also lets you add, edit, delete and clear personal notes stored in a separate local database. Turn on **Use saved notes in local chat** to include the five most recently added notes in future local model requests. Luma saves only notes you enter directly. Disabling the option keeps your notes available for editing or deletion.

Open the panel from Luma's menu or press **Command–Shift–Space** on macOS or **Ctrl–Shift–Space** on Windows while Luma is active. Use **History** to open the conversation list, **Options** to choose lookup or a provider, and the expand button for more reading space. Escape dismisses the panel without clearing the conversation.

In **Settings**, choose a color theme, adjust panel opacity, or turn on **Reduce transparency**, **Reduce panel motion**, or **High contrast**. On macOS 26 and later, AppKit draws Liquid Glass behind the panel and responds to system accessibility changes. Supported Windows 11 configurations use Desktop Acrylic through the Desktop Window Manager. Luma uses a lightweight Qt surface when a native backdrop is unavailable and an opaque surface when reduced transparency or high contrast is enabled.

Use **Read aloud** to play the last saved answer through an installed system voice. In **Settings**, choose the read-aloud voice language separately from the transcription language. Transcription can detect English or German automatically or use your selected language for the next recording. Wake-word detection pauses during playback. [Qt platform speech engines](https://doc.qt.io/qt-6/qttexttospeech-engines.html)

For a local voice command, press and hold **Hold to talk**, or focus it and hold **Space**. Start speaking when Luma shows that it is listening, then release to transcribe. A click on the orb still listens until silence. Starting a voice command stops read-aloud playback. Use **Command–.** on macOS or **Ctrl–.** on Windows to cancel. On first use, grant microphone access in the system prompt, then hold the button again.

## Online lookup

Enable **Online lookup** from the chat panel to fetch dated facts. Luma retrieves population estimates for Switzerland, Germany, Austria, France, the United Kingdom and the United States from the World Bank. It uses the ECB for the latest published reference exchange rates and the Python Software Foundation for the latest stable Python release. For exchange rates, provide two codes such as EUR/CHF. [World Bank indicator](https://data.worldbank.org/indicator/SP.POP.TOTL) · [ECB rates](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html) · [Python releases](https://www.python.org/downloads/)

Ask for **today's news** or **Swiss federal press releases** to see the most recent Swiss federal press release in English or German for the requested period. Luma shows when the release was published in Swiss local time and links to the original for event details. [Swiss federal news API](https://www.admin.ch/de/nsb-schnittstellen)

Each request sends only the fixed provider route and applicable public codes, such as a country and reference year. Providers receive the usual network connection information. The local model does not receive provider webpages. Click a source under a saved answer to open it in your browser, or ask “What sources support this answer?” to show the most recent answer’s citation again.

Online lookup is off by default. Topic-specific news and stock prices remain outside its coverage. If a provider times out, supplies conflicting figures, or lacks the requested observation, Luma reports the gap.

Cancel keeps the saved question and discards the unfinished reply. Cancellation takes effect between generation steps. A native operation already in progress, such as loading model weights, can take longer to stop. Luma waits for that operation before starting another request or completing shutdown.

Automatic history storage is separate from the original Luma database. No V1 data migration occurs.

## Optional cloud chat

In **Integrations**, choose OpenAI or Anthropic and enter a model ID from your account and your own API key. Luma saves the key in macOS Keychain or Windows Credential Manager. **Test saved configuration** checks access to the model without generating a response.

**Assistant** opens in on-device mode. You can switch providers for a question. Luma asks you to approve that individual message before sending it. The request contains the message you typed and the response instructions. Conversation history, memory notes, and files stay on the device. Responses are saved in local history. The provider can charge for usage, and Luma displays the token counts the provider returns. Check account pricing and data policies before using a provider. [OpenAI API pricing](https://openai.com/api/pricing/) · [Claude API pricing](https://platform.claude.com/docs/en/about-claude/pricing)
