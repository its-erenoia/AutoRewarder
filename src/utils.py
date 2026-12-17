"""Shared utility helpers for AutoRewarder."""

import time
import random
import requests

from .config import CURRENT_VERSION, REPO


def human_typing(element, text):
    """
    Simulate human-like typing by sending keys to a web element with random delays.

    Args:
        element: The web element to send keys to.
        text: The text to type into the element.
    """

    for char in text:
        element.send_keys(char)
        time.sleep(random.uniform(0.05, 0.18))


def humanize_queries(queries, logger=None):
    """
    Substitute character by keyboard distance to simulate human typing errors.

    Args:
        queries (list): A list of query strings.
        logger (callable, optional): Logger used to report a skipped pass.
    Returns:
        humanized_queries (list): Queries, some with a simulated typo;
        unchanged if nlpaug is unavailable.
    """
    try:
        import nlpaug.augmenter.char as nac  # type: ignore
    except Exception as e:  # ImportError, or a partially installed nlpaug
        msg = (
            f"[WARNING] Skipping query humanizing — nlpaug unavailable "
            f"({e.__class__.__name__}: {e}). Searching queries as-is."
        )
        (logger or print)(msg)
        return list(queries)

    try:
        mod = nac.KeyboardAug(
            # 100% probability because the 20% overall chance
            # handled outside by the `random` module
            aug_char_p=1.0,
            aug_word_p=1.0,
            # Only one typo per query
            aug_char_max=1,
            aug_word_max=1,
            # Ignore short words
            min_char=4,
            include_upper_case=False,
            include_special_char=False,
            include_numeric=True,
        )
    except Exception as e:  # e.g. its bundled data file is unreadable
        (logger or print)(
            f"[WARNING] Skipping query humanizing — KeyboardAug unavailable "
            f"({e.__class__.__name__}: {e}). Searching queries as-is."
        )
        return list(queries)

    humanized_queries = []

    for query in queries:
        if random.random() < 0.2:
            try:
                modified_query = mod.augment(query)
            except Exception as e:
                (logger or print)(
                    f"[WARNING] Could not humanize a query "
                    f"({e.__class__.__name__}: {e}); using it unchanged."
                )
                humanized_queries.append(query)
                continue
            typo_query = (
                modified_query[0]
                if isinstance(modified_query, list)
                else modified_query
            )
            humanized_queries.append(typo_query)
        else:
            humanized_queries.append(query)

    return humanized_queries


def check_for_updates(logger=None):
    """
    Remote update checks are disabled; always report up-to-date.

    Returns:
        tuple: (False, None)
    """
    return False, None
