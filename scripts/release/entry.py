import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    if len(sys.argv) == 3 and sys.argv[1] == "--release-smoke":
        from smoke import smoke
        smoke(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--desktop-smoke":
        from desktop_smoke import desktop_smoke
        desktop_smoke(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--release-inference":
        from inference import inference
        inference(sys.argv[2])
    else:
        from luma.gui.window import main
        main()
