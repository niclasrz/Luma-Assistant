import logging

from luma.audio.microphone import record_audio
from luma.audio.speech_to_text import transcribe_audio
from luma.core.controller import process_command
from luma.search.matcher import AmbiguousFiles


def main() -> None:
    """Run Luma's terminal interface."""

    # Keep accepting commands until the user enters "exit".
    while True:
        user_input = input("Luma > ").strip()

        # Exit the program.
        if user_input.lower() == "exit":
            break

        # Commands are typed unless voice mode is selected.
        source = "text"

        # Start microphone input.
        if user_input.lower() == "voice":
            source = "voice"

            print("Listening...")

            # Use the system's default input device.
            # Stop recording automatically after a period of silence.
            try:
                audio = record_audio()
            except Exception as error:
                logging.getLogger(__name__).debug("CLI recording failed", exc_info=True)
                print(f"Recording failed: {error}")
                continue

            print("Transcribing...")

            # Transcribe audio locally with Whisper.
            try:
                user_input = transcribe_audio(audio)
            except Exception as error:
                logging.getLogger(__name__).debug("CLI transcription failed", exc_info=True)
                print(f"Transcription failed: {error}")
                continue

            print(f"You said: {user_input}")

        # Pass the recognized command to the controller.
        try:
            response = process_command(user_input, source=source)
        except AmbiguousFiles as error:
            response = error.describe_choices()

        # Print the response.
        print(response)


# Allow the module to be started directly.
if __name__ == "__main__":
    main()
