"""Serialize regular collection and date-targeted retries on the collector."""
from contextlib import contextmanager
import fcntl
from pathlib import Path


@contextmanager
def collection_lock(*, wait=True):
    directory = Path(__file__).resolve().parents[1] / "private" / "collection"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "collector.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise RuntimeError("已有采集任务在运行，跳过本次补抓，稍后再检查") from None
        yield
