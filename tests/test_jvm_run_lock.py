# -*- coding: utf-8 -*-
"""批量校验与调试**共用一把锁**（`core.jvm_debug.RUN_LOCK`）——接线测试。

守的是「调试在跑时点批量校验」这件事：两条链都写 `appservice/args.properties`、
都 `--rerun` 同一个 `:app:testAppDebugUnitTest`。同时跑会互相踩（参数被改写、
两个 Gradle 抢同一份构建产物），而**踩坏的表现是「JVM 坏了」**——用户会去查
环境，实际只要等对方跑完。

这个保护原先只有调试侧有；`core/jvm_debug.py` 里那句「批量校验与调试共用一把锁」
当时描述的是一个**并不存在**的保护（AGENTS #12 那类「读起来像存在的信号」）。
所以这里钉三件事：① 忙时不批量校验、也不动参数文件；② 忙时不把**别人的锁**释放掉；
③ 跑完（含抛异常）一定归还，否则下一次永远「另一个任务在跑」。

**打桩下游、断言收到什么**（本仓库的接线测试写法）：真跑 Gradle 就不叫接线测试了。
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from backend.api import jvm as jvm_api
from backend.jobs import jvm_exec
from core import jvm_debug


class _FakeStore:
    """挡住 `Store()`——测试**不许开真管理库**（那是用户的数据）。

    生产代码统一走 `with Store()`，替身跟上同一协议。
    """

    def __init__(self, *a, **kw) -> None:
        pass

    def __enter__(self) -> "_FakeStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def checks_map(self):
        # 任务体要读一次「跑之前的结论快照」算变化（十-2）。这条测试只管锁的
        # 生命周期，给空快照即可——真库那套在 test_jvm_run_scope 里用临时库盖着
        return {}

    def live_fingerprints(self):
        return {}

    def get_job(self, job_id):
        # manifest 信封要读 retry_of；锁的生命周期测试与它无关，给 None 即可
        return None

    def close(self) -> None:
        pass


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="jvm_lock_"))
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        agsvc = self.tmp / "appservice"
        agsvc.mkdir()
        # `_launcher()` 要它存在才肯往下走
        (agsvc / "legado-gradle.bat").write_text("@echo off\n", encoding="utf-8")
        self.agsvc = agsvc
        self.gradle_calls = 0
        self.args_seen = ""
        self.fail_gradle = False

        for p in (
            mock.patch.object(jvm_exec, "_AGSVC", agsvc),
            mock.patch.object(jvm_api, "data_dir", lambda: self.tmp / "data"),
            mock.patch.object(jvm_exec, "data_dir", lambda: self.tmp / "data"),
            mock.patch.object(jvm_api, "Store", _FakeStore),
            mock.patch.object(jvm_exec, "Store", _FakeStore),
            mock.patch.object(jvm_api, "readiness", lambda repo, sdk="": {"ok": True, "checks": []}),
            mock.patch.object(jvm_api, "_export_sources_file", self._fake_export),
            mock.patch.object(jvm_exec, "_write_meta", lambda rows: "testbatch"),
            mock.patch.object(jvm_exec, "_run_gradle", self._fake_gradle),
            # 机器上**热着一个引擎**时，批量链会改走 daemon（真发请求、真跑 App 引擎），
            # 而这些用例要钉的是 **Gradle 那条链的接线**——批前准备只报 started（不是
            # 「ready」，见 jvm_exec 的 daemon_allowed），让它与「此刻有没有热引擎」无关。
            mock.patch("core.jvm_daemon.prepare",
                       return_value={"outcome": "started", "info": {}}),
            mock.patch.object(jvm_api.settings_store, "load",
                              lambda: {"network": {"proxy": ""}, "jvm": {"app_repo": "X:/repo", "keyword": "我",
                                               "check_timeout": 25, "concurrency": 8,
                                               "depth": "search", "chunk_size": 25}}),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _fake_export(self, st, urls=None, filt=None, dest_path=None) -> pathlib.Path:
        # 签名要与真的一致（批量校验现在会传「只跑这几条」）：少了这个参数，
        # 打桩就成了「只有测试里才成立的那种函数」（实测踩过：TypeError）
        self.seen_urls = urls
        f = pathlib.Path(dest_path or (self.tmp / "batch_src.json"))
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps([{
            "bookSourceUrl": "https://a.com", "bookSourceType": 0,
            "searchUrl": "/search?q={{key}}",
            "ruleSearch": {"bookList": ".book", "name": ".name",
                           "bookUrl": ".item@href"},
            "ruleToc": {"chapterList": ".chapter"},
            "ruleContent": {"content": ".content"},
        }]), encoding="utf-8")
        return f

    def _fake_gradle(self, args_path=None, runtime=None, **kwargs) -> int:
        self.gradle_calls += 1
        self.args_seen = pathlib.Path(args_path).read_text(encoding="utf-8")
        if self.fail_gradle:
            raise RuntimeError("Gradle 炸了")
        out = pathlib.Path(args_path).parent / "results.jsonl"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(json.dumps({"url": "https://a.com/%d" % i, "state": "ok"})
                                 for i in range(3)), encoding="utf-8")
        return 0

    def _call(self) -> dict:
        """走一遍产品链路：请求（预检 + 建任务）→ 把任务跑完 → 返回任务结果。

        任务体直接调、不经过 runner：异常能原样冒出来，`FreeTests` 里那条
        「Gradle 炸了」才断得住。**`store_checks` 打桩**——它真的会去开管理库落库，
        不打桩就写进用户的数据（实测踩过：真库里攒下 183 行假的 a.com 结果，
        而 `_FakeStore` 的注释早写着"测试不许开真管理库"）。落库那步本身由
        `test_jvm_health` 用真临时库盖着。
        """
        async def go():
            submitted = {}

            def capture_submit(kind, payload, lane=None):
                submitted["payload"] = payload
                return "testjob"

            with mock.patch.object(jvm_api.runner, "submit", side_effect=capture_submit):
                r = await jvm_api.jvm_run()
            if not r.get("job_id"):
                return r
            got = await jvm_exec.run_jvm_job("testjob", _FakeStore(), submitted["payload"])
            # 前端看到的是两份拼起来：`started` 来自请求（预检），其余来自任务结果
            return dict(r, **got)

        with mock.patch("core.jvm_health.store_checks", lambda *a, **kw: 0):
            return asyncio.run(go())

    def _args_file(self) -> pathlib.Path:
        # 参数文件现在写在 **data/app_probe/** 下（`core.paths.ARGS_PARTS`），
        # 不再是「挨着启动器」——那条只留给手工场景
        return self.tmp / "data" / "app_probe" / "args.properties"


class BusyTests(_Base):
    """另一个本机引擎任务在跑时，新任务等待锁释放后再执行。"""

    def setUp(self) -> None:
        super().setUp()
        jvm_debug.RUN_LOCK.acquire()
        self.addCleanup(self._release_if_locked)

    @staticmethod
    def _release_if_locked() -> None:
        if jvm_debug.RUN_LOCK.locked():
            jvm_debug.RUN_LOCK.release()

    def test_busy_job_waits_for_existing_jvm_lock(self) -> None:
        release = threading.Timer(0.1, jvm_debug.RUN_LOCK.release)
        release.start()
        r = self._call()
        release.join()
        self.assertTrue(r["started"])
        self.assertTrue(r["ok"])
        self.assertEqual(self.gradle_calls, 1)
        self.assertIn("keyword=我", self.args_seen)
        self.assertFalse(jvm_debug.RUN_LOCK.locked())

class FreeTests(_Base):
    def test_runs_and_releases_the_lock(self) -> None:
        self.assertFalse(jvm_debug.RUN_LOCK.locked())
        r = self._call()
        self.assertTrue(r["started"])
        self.assertTrue(r["ok"])
        self.assertEqual(r["count"], 3)
        self.assertEqual(self.gradle_calls, 1)
        self.assertIn("keyword=我", self.args_seen)
        # 归还了，否则界面上「批量校验」从此永远说「另一个任务在跑」
        self.assertFalse(jvm_debug.RUN_LOCK.locked())

    def test_lock_is_released_even_when_gradle_raises(self) -> None:
        self.fail_gradle = True
        with self.assertRaises(RuntimeError):
            self._call()
        self.assertFalse(jvm_debug.RUN_LOCK.locked())


class SharedWordingTests(_Base):
    """同一把锁、同一个原因 → **同一句话**（两处各写一份必然在界面上分家）。"""

    def test_debug_path_says_the_same_thing(self) -> None:
        jvm_debug.RUN_LOCK.acquire()
        try:
            with mock.patch.object(jvm_debug, "_env_error", lambda: ""):
                out = jvm_debug.run_jvm_debug({"bookSourceUrl": "https://a.com"},
                                              out_path=str(self.tmp / "x.ndjson"))
        finally:
            jvm_debug.RUN_LOCK.release()
        self.assertEqual(out["error"], jvm_debug.BUSY_REASON)


if __name__ == "__main__":
    unittest.main()
