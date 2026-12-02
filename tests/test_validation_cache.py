# -*- coding: utf-8 -*-
"""校验缓存只复用完整事实组合，不按 health 单独复用。"""
import time
import unittest

from core.jvm_health import CACHE_VERSION
from core.validation_cache import judge


def _check(**kw):
    base = {
        "health": "ok", "engine": "jvm", "v": CACHE_VERSION,
        "fingerprint": "fp", "runtime_fingerprint": "rt",
        "probe_depth": 2, "search_probed": True,
        "attempts_json": '[{"route":"direct","result":"ok"}]',
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    base.update(kw)
    return base


class ValidationCacheTests(unittest.TestCase):
    def _judge(self, check=None, **kw):
        args = dict(source_fingerprint="fp", params={"depth": "search"},
                    runtime_fingerprint="rt", ttl=3600)
        args.update(kw)
        return judge(check if check is not None else _check(), **args)

    def test_exact_fact_hits(self):
        self.assertTrue(self._judge().hit)

    def test_health_alone_does_not_hit(self):
        self.assertFalse(self._judge(_check(attempts_json="")).hit)
        self.assertFalse(self._judge(_check(attempts_json='[{"route":"direct","result":"error"}]')).hit)

    def test_fingerprint_version_runtime_and_depth_miss(self):
        self.assertFalse(self._judge(_check(fingerprint="old")).hit)
        self.assertFalse(self._judge(_check(v=CACHE_VERSION - 1)).hit)
        self.assertFalse(self._judge(runtime_fingerprint="old").hit)
        self.assertFalse(self._judge(_check(probe_depth=1)).hit)

    def test_force_and_ttl(self):
        self.assertFalse(self._judge(force=True).hit)
        self.assertFalse(self._judge(_check(checked_at="2000-01-01 00:00:00")).hit)


if __name__ == "__main__":
    unittest.main()
