"""History storage and retrieval for per-account searches."""

import os
import json
from datetime import datetime


class HistoryManager:
    """
    Manages the history of search queries for a single account.
    Each instance is bound to a specific history.json file path.
    """

    def __init__(self, history_file, logger=None):
        """
        Args:
            history_file (str): Absolute path to this account's history.json.
            logger (callable, optional): Logging function.
        """

        self.history_file = history_file
        self._logger = logger

    def _log(self, message):
        if self._logger:
            self._logger(message)

    def get_history(self):
        """
        Retrieve the search history from the JSON file.
        Returns an empty list if the file is missing or unreadable.
        """

        if (
            not os.path.exists(self.history_file)
            or os.path.getsize(self.history_file) == 0
        ):
            return []

        try:
            with open(self.history_file, "r", encoding="utf-8") as file:
                history = json.load(file)

                if not isinstance(history, list):
                    raise ValueError("History data must be a list")

                return history
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            self._log(
                "[ERROR] History file was unreadable or damaged. Starting with a fresh one."
            )

            backup_path = self.history_file + ".backup"

            if os.path.exists(backup_path):
                os.remove(backup_path)

            os.replace(self.history_file, backup_path)

            with open(self.history_file, "w", encoding="utf-8") as file:
                json.dump([], file, indent=4)

            return []

    def save_history(self, history_list):
        """
        Save the search history to a JSON file atomically via a temp file.

        Args:
            history_list (list): The list of search records to save.
        """

        os.makedirs(os.path.dirname(self.history_file), exist_ok=True)

        temp_file = self.history_file + ".tmp"

        with open(temp_file, "w", encoding="utf-8") as file:
            json.dump(history_list, file, indent=4)

        os.replace(temp_file, self.history_file)

    def add_to_history(self, query_text, status):
        """
        Append a search record with the current date, time, query, and status.

        Args:
            query_text (str): The search query text.
            status (str): The status of the search.
        """

        now = datetime.now()
        current_date = now.strftime("%m-%d-%Y")
        current_time = now.strftime("%H:%M:%S")

        new_record = {
            "date": current_date,
            "time": current_time,
            "query": query_text,
            "status": status,
        }

        history_list = self.get_history()
        history_list.append(new_record)
        self.save_history(history_list)


def get_recent_queries_across_accounts(accounts_dir, days=7):
    """
    Collect normalized (lowercased, stripped) search queries used across ALL
    accounts within the last `days` days.

    Used by `_build_queries` to prevent multiple accounts on the same machine
    from issuing identical search terms.
    """
    recent = set()
    if not accounts_dir or not os.path.isdir(accounts_dir):
        return recent

    cutoff = datetime.now().date()
    try:
        entries = os.listdir(accounts_dir)
    except OSError:
        return recent

    for entry in entries:
        hpath = os.path.join(accounts_dir, entry, "history.json")
        if not os.path.isfile(hpath):
            continue
        try:
            with open(hpath, "r", encoding="utf-8") as fh:
                records = json.load(fh)
        except Exception:
            continue
        if not isinstance(records, list):
            continue

        for rec in records:
            if not isinstance(rec, dict):
                continue
            q = str(rec.get("query") or "").strip()
            if not q or q == "N/A":
                continue
            date_str = str(rec.get("date") or "").strip()
            if days and date_str:
                try:
                    rec_date = datetime.strptime(date_str, "%m-%d-%Y").date()
                    if (cutoff - rec_date).days > days:
                        continue
                except ValueError:
                    pass
            recent.add(q.lower())

    return recent
