"""One bounded worker per active review. All host callbacks stay on owner."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import get_ident, Event


class JobCancelled(Exception):
    pass


class NumericJob:
    def __init__(self, pulse, cancelled=lambda: False):
        self.owner = get_ident()
        self.pulse = pulse
        self.cancelled = cancelled
        self.stopped = Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="BendSeqNumeric")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        # Outstanding tasks own only detached inputs and cannot publish results.
        self.stopped.set()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def check(self):
        if get_ident() != self.owner:
            raise RuntimeError("Review callbacks must run on the owner thread")
        if self.stopped.is_set() or self.cancelled():
            self.stopped.set()
            raise JobCancelled

    def run(self, function, *data):
        self.check()
        future = self.pool.submit(function, *data)
        try:
            while not future.done():
                try:
                    future.result(timeout=.012)
                except TimeoutError:
                    # A domain TimeoutError is propagated by result() below.
                    if not future.done():
                        self.pulse()
                        self.check()
            self.check()
            return future.result()
        finally:
            future.cancel()
