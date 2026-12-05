# Offline conversations

The command center stores conversations automatically in a per-user SQLite file under Luma Assistant's independent application-data directory.

Chat loads the local model on the first question that needs it. Consecutive chat and command requests share one resident model. After two minutes of inactivity, Luma releases it. Chat streams replies and includes completed recent exchanges as separate user and assistant turns. Luma removes the oldest exchanges when the model's context fills up.

Basic arithmetic uses the built-in calculator. Chat keeps its content on this computer. When no model is installed, Luma points to Model Setup.

Model Setup offers Light (Qwen 0.5B) and Balanced (1.5B). The first use prefers Balanced and can reuse an installed Light model. Light uses a smaller context window. Existing installations that selected the former Quality profile use Balanced or an installed Light model. Cached model files stay in their current location.

The same profiles use Apple Silicon MLX weights on macOS and GGUF weights with the packaged Windows CPU runtime. Windows source installs need the `windows-ai` extra. Model Setup shows the download size, license links and model cache location. Choose a context limit there to trade recent history for memory use.

Choose **Change chat storage** to use a Luma-managed subfolder on another drive or directory. Existing weights stay in their previous location. **Use default** returns to Luma's application-data directory. **Remove chat model** removes the confirmed chat download in the current location. Speech and wake-word models stay in the application-data directory.

Search matches conversation titles and message text locally. Select a conversation to export its full transcript and source links to a text file or to delete it with confirmation. In **Privacy**, keep conversations until manual deletion or remove them after 30, 90 or 365 days of inactivity. Luma applies the retention rule when you open the command center and hourly while it is open. You can also clear all conversation history there.

In **Privacy**, use **Back up history** to save conversations, messages, dates and source links to a readable `.jsonl` file up to 32 MB. Store it somewhere private. **Restore** adds conversations from that file and skips conversations already present. Your current retention setting still applies to restored history. Memory notes, settings and account credentials live outside the backup.

**Privacy** also lets you add, edit, delete and clear personal notes stored in a separate local database. Turn on **Use saved notes in local chat** to include the five most recently added notes in future local model requests. Luma saves only notes you enter directly. Disabling the option keeps your notes available for editing or deletion.

Open the panel from Luma's menu or press **Command–Shift–Space** on macOS or **Ctrl–Shift–Space** on Windows while Luma is active. Use **History** to open the conversation list and **Options** for online lookup and model setup. The panel grows when these sections need more room, and you can drag its lower corner for more reading space. Escape or **Done** dismisses the panel without clearing the conversation or quitting Luma.

In **Settings → Appearance**, choose System, Light, or Dark. Luma follows the operating system's transparency and contrast preferences. Drag the lower corner of the orb panel to resize it.

Under **Settings → Voice input**, choose Automatic, English, or German transcription. Voice commands return text.

For a local voice command, press and hold **Hold to talk**, or focus it and hold **Space**. Start speaking when Luma shows that it is listening, then release to transcribe. A click on the orb still listens until silence. Use **Command–.** on macOS or **Ctrl–.** on Windows to cancel. On first use, grant microphone access in the system prompt, then hold the button again.

## Online lookup

Enable **Online lookup** from the chat panel to fetch dated facts. Luma retrieves population estimates for Switzerland, Germany, Austria, France, the United Kingdom and the United States from the World Bank. It uses the ECB for the latest published reference exchange rates and the Python Software Foundation for the latest stable Python release. For exchange rates, provide two codes such as EUR/CHF. [World Bank indicator](https://data.worldbank.org/indicator/SP.POP.TOTL) · [ECB rates](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html) · [Python releases](https://www.python.org/downloads/)

Ask for **today's news** or **Swiss federal press releases and NASA technology updates** to see the most recent Swiss federal press release in English or German for the requested period. Luma shows when the release was published in Swiss local time and links to the original for event details. [Swiss federal news API](https://www.admin.ch/de/nsb-schnittstellen)

Each request sends only the fixed provider route and applicable public codes, such as a country and reference year. Providers receive the usual network connection information. The local model does not receive provider webpages. Click a source under a saved answer to open it in your browser, or ask “What sources support this answer?” to show the most recent answer’s citation again.

Online lookup is off by default. If a provider times out, supplies conflicting figures, or lacks the requested observation, Luma reports the gap.

### Web search

With Online lookup on, Luma also searches the web for current events, explicit search requests, software versions, documentation, error messages, comparisons and requests for sources. Try “What is happening in Switzerland today?”, “Search the internet for the latest information about Rust”, “What is the latest version of numpy?”, “Find the official documentation for httpx”, “Search for information about this error: …”, “Compare the Raspberry Pi 5 and the Raspberry Pi 4” or “Summarize https://www.python.org/downloads/”. Ordinary questions, calculations and commands stay on the device. After a question, “Search the web for the latest information about this” searches for that question’s subject. Questions about your own calendar, files, screen or selection never become web searches.

Typed and spoken requests share the same commands, without a model: for example “What is on my calendar today?”, “Find the tax document”, “Summarize the text I selected”, “Explain the text on my screen”, “Keep my Mac awake for two hours”, “Organize my Downloads folder” and “Put VS Code on the left and Brave on the right”. German phrasing such as „Was steht heute in meinem Kalender?“ and „Halte meinen Mac zwei Stunden wach“ works too. Organizing files and changing calendar events still ask for confirmation first.

Luma never opens a browser for this. It queries documented services that need no account: Wikipedia and its daily Current events page, Swiss federal press releases, the GDELT news index, Hacker News, Stack Overflow, PyPI, npm and GitHub releases, plus a website you name. It reads the most relevant pages, keeps short excerpts and lets the local model write the answer with numbered citations. The sources appear beneath the answer with their site, publication date when the page states one, retrieval date, and whether the page itself was read or only a search result was available. The closing note states that the summary was generated on this computer. Check the sources for important details; small local models can misattribute a citation.

For general web results beyond these sources, open **Settings → Privacy → Web search** and choose **Brave Search API** with your own key, which Brave bills by usage, or a **SearXNG instance** with JSON output enabled. The key stays in the system credential vault. [Brave Search API](https://brave.com/search/api/) · [SearXNG search API](https://docs.searxng.org/dev/search_api.html)

Only a short search query leaves the computer. Luma removes file paths, email addresses, IP addresses and long identifiers from it, and never sends conversation history, saved notes, documents or clipboard contents. Requests about your own files, calendar, clipboard or screen stay local, and messages that look like they contain a password, key or token are not searched. Web content is treated as untrusted data: Luma fetches only public HTTPS addresses, refuses local and private network addresses, re-checks every redirect, accepts only text formats, limits sizes and waits, and instructs the model to ignore instructions inside pages. Retrieved content never triggers actions. With Online lookup off, Luma sends nothing and says when a request needs the web.

Wikipedia limits clients that do not identify a contact, and GDELT asks for at most one request every five seconds. When a provider is unavailable, Luma uses the others and says so if nothing usable was retrieved.

Cancel keeps the saved question and discards the unfinished reply. Cancellation takes effect between generation steps. A native operation already in progress, such as loading model weights, can take longer to stop. Luma waits for that operation before starting another request. Quitting waits at most six seconds for such operations.

Automatic history storage is separate from the original Luma database. No V1 data migration occurs.

With online lookup enabled, ask for the latest technology news to fetch the latest dated update from NASA’s Technology feed. Luma shows the publication and retrieval time and links to the original article. Voice replies show the same source link beneath the orb. [NASA’s public feeds](https://www.nasa.gov/rss-feeds/)

## Models and providers

Chat, voice commands, selected text and screen summaries use on-device models only. Luma no longer includes the OpenAI and Anthropic integrations. Model backends implement the interface in `luma.ai.backend` and are created in `luma.ai.factory`, so another provider can be added there without changing the chat surfaces.

Installations that used those integrations start normally. Luma removes the saved provider model IDs and cloud-vision choice at startup and never reads saved provider API keys. To remove a key from this computer, delete the `com.niclasrz.lumaassistant.cloud-openai` or `com.niclasrz.lumaassistant.cloud-anthropic` entry in Keychain Access or Windows Credential Manager.

### Optional status overlay

Enable the status overlay in Appearance to follow activity above the orb. It expands for operation details and structured results. **Preview answers from public sources** also shows a short excerpt of eligible sourced answers over other apps. Quiet mode hides the overlay. Open the orb or its panel for the full answer and source links.

Ask for a stock price or index level with **Online lookup** enabled. Quotes use [Twelve Data](https://twelvedata.com/docs/market-data/quote) and your own API key, stored in the system credential vault under **Options › Market data**. Available exchanges, market sessions and rate limits depend on your [provider plan](https://twelvedata.com/pricing). Luma labels delayed prices, distinguishes tracked funds from index levels, and asks you to choose when a name matches several companies.

Ask “What's the weather?”, “Will it rain tomorrow?”, “What's the weather on Friday in Zurich?”, “Wie wird das Wetter morgen?” or “Regnet es morgen bei mir?” by voice or in the Assistant. Luma uses the place you name, then for short follow-ups such as “What about Friday?” the place of the previous weather answer. Otherwise it uses your current location, then the default weather location from **Setup and Indexed Folders**. “At my location” or “bei mir” always means your current location. On macOS, Luma asks for When In Use location access the first time and requests one approximate position per question; it never tracks location in the background. On Windows, Luma uses the Windows location service when “Let desktop apps access your location” is on. Luma never estimates location from your IP address.

Answers cover current conditions, today, tomorrow, the day after, weekdays and dates up to 16 days ahead, with hourly values on request. Dates follow the destination's own time zone. When a name is shared, Luma picks a clearly larger place, such as Zurich in Switzerland, or asks which one you mean, such as Springfield. Broad regions such as Bali use their stated central point. Weather sends only the place name or coordinates rounded to about 1 km to Open-Meteo and needs an internet connection whether or not online lookup is on. The free Open-Meteo API is for non-commercial use. [Open-Meteo forecast documentation](https://open-meteo.com/en/docs) and [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
