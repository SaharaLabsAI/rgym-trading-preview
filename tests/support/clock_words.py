"""The words no text an agent reads may hold: those that say the time of a run is made by the framework.

An agent must behave in a run as it would on a live system. So nothing it is given, and nothing a service answers,
says "simulated" or names a clock: not the files a run copies into the agent's workspace, not a run config's
instructions and wake messages, not a program's own files, not a service's description of itself or its error
texts. Each test that guards a set of texts imports the pattern from here and adds the words of its own subject
(a service's tests add the words for how that service gets its data).

    from clock_words import CLOCK, clock_lines
"""
import re

CLOCK = re.compile(r"simulat|\bclock\b", re.IGNORECASE)


def clock_lines(text: str) -> list[tuple[int, str]]:
    """The lines of `text` that hold one of the words: (line number from 1, the line)."""
    return [(n, line) for n, line in enumerate(text.splitlines(), 1) if CLOCK.search(line)]
