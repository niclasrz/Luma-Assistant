# Offline conversations

The command center stores conversations automatically in a per-user SQLite file under Luma Assistant's independent application-data directory.

Chat loads the local model on the first question that needs it. Consecutive chat and command requests share one resident model. After two minutes of inactivity, Luma releases it. Chat streams replies and includes completed recent exchanges as separate user and assistant turns. Luma removes the oldest exchanges when the model's context fills up.

Basic arithmetic uses the built-in calculator. Chat keeps its content on this computer. When no model is installed, Luma points to Model Setup. For questions about live figures, Luma explains that the offline model cannot verify the answer.

Model Setup offers Light (Qwen 0.5B), Balanced (1.5B), and Quality (3B). The first use defaults to Balanced and can reuse a compatible model already installed. Light uses a smaller context window. Quality requires at least 12 GiB of detected RAM in Luma and falls back to an installed Balanced or Light model when resources or weights are unavailable. The 3B weights use the Qwen Research license and are downloaded only after explicit confirmation.

The same profiles use Apple Silicon MLX weights on macOS and GGUF weights with the optional Windows local AI runtime. Model Setup shows the download size, license links and model cache location. Choose a context limit there to trade recent history for memory use.

The conversation panel supports creating, selecting, and deleting conversations. Export, configurable retention, and long-term memory remain on the roadmap.

Cancel keeps the saved question and discards the unfinished reply. Cancellation takes effect between generation steps. A native operation already in progress, such as loading model weights, can take longer to stop. Luma waits for that operation before starting another request or completing shutdown.

Automatic history storage is separate from the original Luma database. No V1 data migration occurs.
