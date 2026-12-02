"""本地用户数据的原子保存。"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import uuid

from .mapdata import ROOT

BEIJING = timezone(timedelta(hours=8))


def beijing_now():
    return datetime.now(BEIJING).isoformat(timespec="seconds")


class UserStore:
    def __init__(self, path=ROOT / "data" / "user.json"):
        self.path = Path(path)
        self.data = {"done": {}, "markers": {}, "filters": {},
                     "collapsed": False, "hide_done": False, "theme": "dark",
                     "lan": {"enabled": False, "port": 8765}}
        if self.path.exists():
            self.data.update(json.loads(self.path.read_text(encoding="utf-8")))
        self.data.pop("eggs", None)  # 记录蛋功能已移除，清掉旧数据

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             delete=False) as output:
                temporary = Path(output.name)
                json.dump(self.data, output, ensure_ascii=False, indent=2)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def done(self, region):
        return set(self.data["done"].get(region, ()))

    def toggle(self, region, point_id):
        done = point_id not in self.done(region)
        self.set_done(region, point_id, done)
        self.save()
        return done

    def set_done(self, region, point_id, done):
        ids = self.done(region)
        if (point_id in ids) == done:
            return False
        if done:
            ids.add(point_id)
        else:
            ids.remove(point_id)
        self.data["done"][region] = sorted(ids)
        return True

    def markers(self, region):
        return self.data["markers"].setdefault(region, [])

    def add_marker(self, region, name, x, y):
        entry = {"id": uuid.uuid4().hex, "name": name, "x": x, "y": y}
        self.markers(region).append(entry)
        self.save()
        return entry
