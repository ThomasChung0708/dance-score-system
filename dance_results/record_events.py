"""Bounded, process-local receipts for committed plays."""
from collections import deque
import threading

from .library_service import LibraryError


class RecordEventFeed:
    """Keep record IDs only; startup never reconstructs events from saved plays."""

    def __init__(self, capacity=20):
        self._records = deque(maxlen=capacity)
        self._lock = threading.Lock()

    def publish(self, record_id):
        with self._lock:
            if record_id not in self._records:
                self._records.append(record_id)

    def snapshot(self):
        with self._lock:
            return list(self._records)


class RecordStorageStatus:
    """Receipt feed contract behind GET /api/reviews/storage."""

    def __init__(self, database_path, service, submissions, event_feed=None):
        self.database_path = database_path
        self.service = service
        self.submissions = submissions
        self.event_feed = event_feed if event_feed is not None else RecordEventFeed()

    def status(self):
        events = self.event_feed.snapshot()
        library_ready = self.service.path.is_file()
        receipts = []
        if library_ready and events:
            try:
                library = self.service.open()
            except LibraryError as error:
                if error.status != 409:
                    raise
                library_ready = False
            else:
                with library:
                    receipts = [
                        self.submissions._record(
                            library.connection,
                            record_id,
                            include_evidence=False,
                        )
                        for record_id in events
                    ]
        catalog_path = str(self.database_path)
        for receipt in receipts:
            receipt['catalog_path'] = catalog_path
        return {
            'mode': 'GAME',
            'enabled_at': None,
            'events': receipts,
            'diagnostics': {},
            'library_ready': library_ready,
        }
