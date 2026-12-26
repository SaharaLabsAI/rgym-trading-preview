"""The window program's second process: sleeps in steps until an instant, so that time can pass between the stream's
items (window.py starts it and waits for it).

    python3 sleeper.py <end_ns> <chunk_s>

Each step is time.sleep(min(chunk_s, seconds left)); the last one ends at end_ns. Prints `WAKE <time_ns>` after each.
"""
import sys
import time


def main() -> None:
    end_ns, chunk_s = int(sys.argv[1]), float(sys.argv[2])
    while True:
        left = end_ns - time.time_ns()
        if left <= 0:
            return
        time.sleep(min(chunk_s, left / 1e9))
        print("WAKE", time.time_ns(), flush=True)


if __name__ == "__main__":
    main()
