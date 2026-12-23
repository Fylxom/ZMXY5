"""程序自动更新（zmxy/appupdate.py）：版本比较、读 Release、下载校验、替换失败时换回。不联网。"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from zmxy import appupdate
from tests.support import UPDATE_TEST_D as TEST_D, UPDATE_TEST_N as TEST_N


def sign(tag: str, sha256: str) -> bytes:
    size = (TEST_N.bit_length() + 7) // 8
    return pow(int.from_bytes(appupdate.signing_block(tag, sha256, size), "big"), TEST_D, TEST_N).to_bytes(size, "big").hex().encode() + b"\n"


class Resp(io.BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


def release_json(tag: str, assets: tuple[str, ...] = (appupdate.EXE, appupdate.EXE + ".sha256")) -> bytes:
    return json.dumps({"tag_name": tag, "body": "修了几个问题",
                       "assets": [{"name": n, "browser_download_url": f"https://dl/{n}", "size": 3} for n in assets]}).encode()


class VersionTest(unittest.TestCase):
    def test_order(self) -> None:
        self.assertEqual(appupdate.version_key("V1.10.2"), ((1, 10, 2), (1, 0)))
        order = ["V1.4", "V1.4.1-beta1", "V1.4.1", "V1.5-beta", "V1.5-beta2", "V1.5-beta10", "V1.5", "V1.5.1", "V1.10-beta1", "V1.10"]
        for old, new in zip(order, order[1:]):  # 测试版比同号正式版旧，测试版之间按后面的数
            self.assertTrue(appupdate.newer(new, old), (old, new))
            self.assertFalse(appupdate.newer(old, new), (old, new))
        self.assertEqual([t for t in order if appupdate.is_beta(t)], [t for t in order if "beta" in t])
        self.assertTrue(appupdate.newer("V1.10", "V1.9"))
        self.assertTrue(appupdate.newer("v1.4", "V1.3"))
        self.assertFalse(appupdate.newer("V1.3", "V1.3"))
        self.assertFalse(appupdate.newer("V1.2", "V1.3"))
        self.assertFalse(appupdate.newer("beta", "V1.3"))
        self.assertFalse(appupdate.newer("V2.0", None))  # 源码运行不更新
        self.assertTrue(appupdate.newer("V1.4-beta2", "V1.3"))
        for bad in ("V9/../../../evil/x/releases/download/V9", "V9?x", "V9#", "V9 ", "V9\n", "V9%2f", "V9@evil", " V9", "V９", "V1.5beta2", "V1.5-rc1", "V1.5-beta2-x"):  # 镜像可能乱给：会拼进下载地址
            self.assertFalse(appupdate.newer(bad, "V1.3"), bad)


class PublishTest(unittest.TestCase):
    """发布工具（gh 是假的，不联网）：测试版号一定发成预览版。"""

    def publish(self, tag: str, *more: str) -> list[str]:
        import io
        import sys
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        with mock.patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "tools"), *sys.path]):
            import publish
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home) / "release" / tag
            folder.mkdir(parents=True)
            exe = folder / appupdate.EXE
            exe.write_bytes(b"x")
            Path(f"{exe}.sha256").write_text(hashlib.sha256(b"x").hexdigest() + "  x")
            Path(f"{exe}.sig").write_text("00")
            (folder / publish.NOTES).write_text("说明", encoding="utf-8")
            with mock.patch.object(publish, "PROJECT", Path(home)), mock.patch.object(sys, "argv", ["publish.py", tag, *more]), \
                    mock.patch.object(appupdate, "signed", return_value=True), mock.patch.object(publish.ghcli, "find", return_value="gh"), \
                    mock.patch("builtins.input", return_value="y"), mock.patch.object(publish.subprocess, "call", return_value=0) as call, \
                    redirect_stdout(io.StringIO()):
                publish.main()
        return call.call_args.args[0]

    def test_beta_is_always_a_preview(self) -> None:
        self.assertIn("--prerelease", self.publish("V1.5-beta1"))
        self.assertIn("--prerelease", self.publish("V1.5", "--preview"))
        self.assertNotIn("--prerelease", self.publish("V1.5"))
        with self.assertRaisesRegex(SystemExit, "V1.5-beta1"):
            self.publish("V1.5beta2")


class SignatureTest(unittest.TestCase):
    EMPTY = hashlib.sha256(b"").hexdigest()

    def test_built_in_key_accepts_the_real_signature(self) -> None:
        """用开发机上那把私钥签的（版本 V0.0、空文件）：公钥被改掉时这里会失败——换了它，已经发出去的程序就不认新版的签名。"""
        real = ("14800b4def8560dbb5af08b11cee9708ad641f1193efc16bd2ba024b7cc6f63382085004c039392d3a9a5bc0f8a5358ae2b80e3a61786ffd3fde4d36aac5ba88"
                "de8aeb0866aec9f9d4be5a4b43d3763db0a921224cfdf61d57797488e649d18e0ebb7180d722f56a04f45d2209c84c73970c74b9c511d2d6fb5a8bb9da8b988f"
                "ee0df28a006ef05575f51b2179d6a28f73c0bb305e8175cdc51426caa92f7cee580c886e436b6c3ffeb6c1caaec3f56a4a4fff48d1d7a09d411209b20b6c3efe"
                "bb49c9a2a1af2eab279ad55f441b50cfa06422acc6ff9d1348d728bcdb1f60f204ff43ebf11e8a2567996a5e0351bd657e189ee88af84ca4bfa7fd22078c0d77"
                "f51483cc355f3bcf24473aef64acb35aa06ea7b7284cd3a8d94b4bc3fcf3b8550f4b21551fb2ccf134784e9363dc8f2559184f10a5bff73cd8c63cb6c3f5fd12"
                "dd2e6a7c84507d936f7e570c998e31022324e4e0800d2ccc539081a56d01ac2b30c6b9f5af841a190be87624ac53125ec9fd6a476b0f44d9bc64d54bf0cc96c6")
        self.assertTrue(appupdate.signed("V0.0", self.EMPTY, real))
        self.assertTrue(appupdate.signed("V0.0", self.EMPTY.upper(), real.upper()))
        other = hashlib.sha256(b"x").hexdigest()
        changed = ("0" if real[-1] != "0" else "1").join((real[:-1], ""))
        for tag, sha, sig in (("V0.1", self.EMPTY, real), ("V0.0", other, real), ("V0.0", self.EMPTY, changed), ("V0.0", self.EMPTY, real[2:]),
                              ("V0.0", self.EMPTY, "00" + real), ("V0.0", self.EMPTY, ""), ("V0.0", self.EMPTY, "0" * 768), ("V0.0", self.EMPTY, "f" * 768),
                              ("V0.0", self.EMPTY, f"{1:0768x}"), ("V0.0", self.EMPTY, f"{appupdate.UPDATE_KEY + 1:0768x}"), ("V0.0", self.EMPTY, real + "\n")):
            self.assertFalse(appupdate.signed(tag, sha, sig))

    def test_loose_padding_is_refused(self) -> None:
        """填充短一截、后面塞垃圾（常见的伪造办法）：整段比对，不认。"""
        size = (TEST_N.bit_length() + 7) // 8
        block = appupdate.signing_block("V1.4", self.EMPTY, size)
        tail = block[block.index(b"\x00", 2):]
        for forged in (b"\x00\x01" + b"\xff" * 8 + tail + bytes(size - 10 - len(tail)), b"\x00\x02" + block[2:]):
            sig = pow(int.from_bytes(forged, "big"), TEST_D, TEST_N).to_bytes(size, "big").hex()
            self.assertFalse(appupdate.signed("V1.4", self.EMPTY, sig, TEST_N))
        self.assertTrue(appupdate.signed("V1.4", self.EMPTY, sign("V1.4", self.EMPTY).decode().strip(), TEST_N))


class UpdateTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.exe = Path(tmp.name) / appupdate.EXE
        self.exe.write_bytes(b"old")
        def offline(*extra):  # 测试里一律不联网：没单独模拟的请求都当成连不上
            def open_(request, timeout=0):
                raise OSError("测试里不联网")
            return open_
        for name, value in (("exe_path", lambda: self.exe), ("current_version", lambda: "V1.3"), ("REPO", "someone/zmxy5"),
                            ("_opener", offline), ("UPDATE_KEY", TEST_N)):
            patch = mock.patch.object(appupdate, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.stuck = threading.Event()  # 一直不答的线路等着它，测完放行
        self.addCleanup(self.finish_asking)

    def finish_asking(self) -> None:
        """没用上的线路还在后台问：等它们结束，不留到别的测试里。"""
        self.stuck.set()
        for thread in threading.enumerate():
            if thread.name == "update-ask":
                thread.join(10)

    def serve(self, pages: dict[str, bytes], before: dict | None = None) -> None:
        """pages：地址 → 内容，没有的当成连不上。before：线路 → 回答之前先做什么（等一会儿、一直不答）。"""
        fetched = self.fetched = []
        def get(url: str, accept: str = "", mirror: str = appupdate.DIRECT, timeout: float = 0) -> Resp:
            url = appupdate.MIRRORS[mirror][1] + url
            fetched.append(url)
            if before and mirror in before:
                before[mirror]()
            if url not in pages:
                raise appupdate.UpdateError("连不上")
            return Resp(pages[url])
        patch = mock.patch.object(appupdate, "_get", get)
        patch.start()
        self.addCleanup(patch.stop)

    def test_check(self) -> None:
        api = appupdate.API.format(repo="someone/zmxy5")
        self.serve({api: release_json("V1.4")})
        rel = appupdate.check()
        self.assertIsNotNone(rel)
        self.assertEqual((rel.tag, rel.notes), ("V1.4", "修了几个问题"))
        self.assertTrue(rel.exe_url.endswith(appupdate.EXE) and rel.sha_url.endswith(".sha256"))
        self.serve({api: release_json("V1.3")})
        self.assertIsNone(appupdate.check())
        self.serve({api: release_json("V1.5", (appupdate.EXE,))})
        with self.assertRaisesRegex(appupdate.UpdateError, "缺少"):
            appupdate.check()

    def test_preview(self) -> None:
        """接收预览版：从发布列表里取版本最大的（含预览版，不看草稿）；不接收只读正式版接口。"""
        def rel(tag: str, **kw) -> dict:
            return {**json.loads(release_json(tag)), **kw}
        listing = json.dumps([rel("V1.4", prerelease=True), rel("V1.5", draft=True), rel("V1.3.9")]).encode()
        api = appupdate.API.format(repo="someone/zmxy5")
        self.serve({appupdate.RELEASES.format(repo="someone/zmxy5"): listing, api: release_json("V1.3.9")})
        got = appupdate.check(preview=True)
        self.assertEqual((got.tag, got.preview), ("V1.4", True))
        self.assertEqual(appupdate.check().tag, "V1.3.9")  # 正式版
        self.assertFalse(appupdate.check().preview)
        listing = json.dumps([rel("V1.5-beta1", prerelease=True), rel("V1.5-beta2", prerelease=True), rel("V1.4")]).encode()
        self.serve({appupdate.RELEASES.format(repo="someone/zmxy5"): listing})
        self.assertEqual(appupdate.check(preview=True).tag, "V1.5-beta2")
        listing = json.dumps([rel("V1.5-beta2", prerelease=True), rel("V1.5")]).encode()
        self.serve({appupdate.RELEASES.format(repo="someone/zmxy5"): listing})
        with mock.patch.object(appupdate, "current_version", lambda: "V1.5-beta2"):  # 装着测试版：收到同号的正式版
            self.assertEqual(appupdate.check(preview=True).tag, "V1.5")

    def test_redirect_fallback(self) -> None:
        """接口直连、镜像都查不到：几条线路一起读 releases/latest 的跳转拿正式版版本号；跳到发布列表页 = 还没发布；直连不退回。"""
        import urllib.error

        def opener(location: str, other: str | None = None, lines: tuple[str, ...] = ("ghproxy",)):
            """other：lines 这几个镜像跳到哪里（不给 = 一样）；空 = 打不开这一页（404）。"""
            def open_(request, timeout=0):
                second = other is not None and request.full_url.startswith(tuple(appupdate.MIRRORS[k][1] for k in lines))
                where = other if second else location
                raise urllib.error.HTTPError(request.full_url, 302 if where else 404, "Found", {"Location": where}, None)
            return lambda *extra: open_
        with mock.patch.object(appupdate, "_newest", side_effect=appupdate.UpdateError("查不到")):
            with mock.patch.object(appupdate, "_opener", opener("https://ghfast.top/https://github.com/someone/zmxy5/releases/tag/V1.4")):
                rel = appupdate.check("ghfast")
            self.assertEqual((rel.tag, rel.sha256), ("V1.4", ""))  # 没有 GitHub 校验值：下载时读 .sha256
            self.assertEqual(rel.exe_url, "https://github.com/someone/zmxy5/releases/download/V1.4/ZMXY5.exe")
            with mock.patch.object(appupdate, "_opener", opener("https://github.com/someone/zmxy5/releases/tag/V1.3")):
                self.assertIsNone(appupdate.check("ghfast"))  # 不比现在新
            with mock.patch.object(appupdate, "_opener", opener("https://github.com/someone/zmxy5/releases")):
                self.assertIsNone(appupdate.check("ghfast"))  # 还没发布
            home = "https://gh-proxy.com/#https://github.com/someone/zmxy5/releases"  # 镜像跳到自己的首页：不算回答
            good = "https://github.com/someone/zmxy5/releases/tag/V1.4"
            for other in (home, home + "/tag/V1.3", ""):  # 镜像答不了：用另一个镜像的；镜像都不行，用直连网页的
                for lines in (("ghproxy",), ("ghfast", "ghproxy")):
                    with mock.patch.object(appupdate, "_opener", opener(good, other, lines)):
                        self.assertEqual(appupdate.check("ghproxy").tag, "V1.4")
            with mock.patch.object(appupdate, "_opener", opener(home)), self.assertRaisesRegex(appupdate.UpdateError, "所有镜像"):
                appupdate.check("ghproxy")
            with self.assertRaisesRegex(appupdate.UpdateError, "查不到"):
                appupdate.check(appupdate.DIRECT)

    def test_mirror(self) -> None:
        """选了镜像：查版本先直连接口，连不上再所有镜像一起问；下载（含校验文件）走镜像。"""
        api = appupdate.API.format(repo="someone/zmxy5")
        pre = appupdate.MIRRORS["ghfast"][1]
        self.serve({pre + api: release_json("V1.4")})
        self.assertEqual(appupdate.check("ghfast").tag, "V1.4")
        self.assertEqual(self.fetched[0], api)
        other = appupdate.MIRRORS["ghproxy"][1]  # 选中的镜像不转发接口：换别的镜像查
        self.serve({other + api: release_json("V1.4")})
        self.assertEqual(appupdate.check("ghfast").tag, "V1.4")
        self.assertEqual((self.fetched[0], set(self.fetched)), (api, {api, pre + api, other + api}))
        self.serve({})
        with self.assertRaisesRegex(appupdate.UpdateError, "所有镜像"):
            appupdate.check("ghfast")
        with self.assertRaisesRegex(appupdate.UpdateError, "连不上"):
            appupdate.check(appupdate.DIRECT)
        good = hashlib.sha256(b"new").hexdigest()
        rel = appupdate.Release("V1.4", "", "https://dl/exe", "https://dl/sha", 3)
        self.serve({pre + "https://dl/exe": b"new", pre + "https://dl/sha": good.encode(), pre + "https://dl/exe.sig": sign("V1.4", good)})
        self.assertEqual(appupdate.download(rel, mirror="ghfast").read_bytes(), b"new")
        self.assertTrue(all(u.startswith(pre) for u in self.fetched))
        self.assertEqual(appupdate.page_url(), "https://github.com/someone/zmxy5")

    def lines(self) -> tuple[str, str, str]:
        """接口地址：直连、镜像 1、镜像 2。"""
        api = appupdate.API.format(repo="someone/zmxy5")
        return api, *(appupdate.MIRRORS[k][1] + api for k in ("ghfast", "ghproxy"))

    def test_direct_answer_is_enough(self) -> None:
        """直连很快就答了：不问镜像。只选直连的：等多久都不问镜像。"""
        api, one, two = self.lines()
        self.serve({api: release_json("V1.4"), one: release_json("V9"), two: release_json("V9")})
        self.assertEqual(appupdate.check("ghproxy").tag, "V1.4")
        self.assertEqual(self.fetched, [api])
        self.serve({one: release_json("V9")})
        with mock.patch.object(appupdate, "HEAD_START", 0), self.assertRaisesRegex(appupdate.UpdateError, "连不上"):
            appupdate.check(appupdate.DIRECT)
        self.assertEqual(self.fetched, [api])

    def test_mirrors_are_asked_together_when_direct_is_slow(self) -> None:
        """直连一直不答：所有镜像同时问，有一个答了就用，不等别的超时。"""
        api, one, two = self.lines()
        both = threading.Barrier(2, timeout=10)  # 两个镜像都问上了才放行：一个一个问会卡在这里报错
        hang = {appupdate.DIRECT: self.stuck.wait, "ghfast": both.wait, "ghproxy": both.wait}
        with mock.patch.object(appupdate, "HEAD_START", 0), mock.patch.object(appupdate, "DIRECT_GRACE", 0):
            self.serve({two: release_json("V1.4")}, hang)
            self.assertEqual(appupdate.check("ghfast").tag, "V1.4")
            self.serve({two: release_json("V1.3")}, hang)  # 都说没有新版、直连一直不答：等一小会儿就算没有
            self.assertIsNone(appupdate.check("ghfast"))
            self.serve({two: release_json("V1.4")}, {appupdate.DIRECT: self.stuck.wait, "ghfast": self.stuck.wait})  # 另一个镜像也不答
            self.assertEqual(appupdate.check("ghfast").tag, "V1.4")

    def test_failed_direct_does_not_wait(self) -> None:
        """直连马上报错：立刻问镜像，不等满 HEAD_START；直连已经没戏了，镜像说有新版就直接用。"""
        api, one, two = self.lines()
        self.serve({one: release_json("V1.4")})
        start = time.monotonic()
        with mock.patch.object(appupdate, "HEAD_START", 60), mock.patch.object(appupdate, "DIRECT_GRACE", 60), \
                mock.patch.object(appupdate, "CHECK_TIMEOUT", 60):
            self.assertEqual(appupdate.check("ghproxy").tag, "V1.4")
        self.assertLess(time.monotonic() - start, 30)

    def test_direct_checksum_is_waited_for_when_a_mirror_reports_a_new_version(self) -> None:
        """镜像先说有新版：再等直连一会儿，用直连给的校验值（镜像改不了）。"""
        api, one, two = self.lines()
        infos = {}
        for name, digit in (("direct", "a"), ("mirror", "b")):
            infos[name] = json.loads(release_json("V1.4"))
            infos[name]["assets"][0]["digest"] = "sha256:" + digit * 64
        told, took = threading.Event(), appupdate._next

        def watch(answers, until):  # 镜像的回答收下以后，直连才答
            hit = took(answers, until)
            if hit and hit[0] == "ghfast":
                told.set()
            return hit
        self.serve({api: json.dumps(infos["direct"]).encode(), one: json.dumps(infos["mirror"]).encode()},
                   {appupdate.DIRECT: lambda: told.wait(10)})
        with mock.patch.object(appupdate, "HEAD_START", 0), mock.patch.object(appupdate, "_next", watch):
            self.assertEqual(appupdate.check("ghfast").sha256, "a" * 64)
        self.assertTrue(told.is_set())

    def test_a_mirror_cannot_hide_the_new_version(self) -> None:
        """镜像抢先说“没有新版”（缓存旧了，或故意不让用户收到更新）：再等一会儿，直连或别的镜像说有就听有的。"""
        api, one, two = self.lines()
        told, took = threading.Event(), appupdate._next

        def watch(answers, until):  # 镜像的回答收下以后，别的线路才答
            hit = took(answers, until)
            if hit and hit[0] == "ghfast":
                told.set()
            return hit
        late = lambda: told.wait(10)
        for pages, waits in (({api: release_json("V1.4"), one: release_json("V1.3")}, {appupdate.DIRECT: late}),
                             ({one: release_json("V1.3"), two: release_json("V1.4")}, {"ghproxy": late})):
            told.clear()
            self.serve(pages, waits)
            with mock.patch.object(appupdate, "HEAD_START", 0), mock.patch.object(appupdate, "_next", watch):
                self.assertEqual(appupdate.check("ghfast").tag, "V1.4")

        def tag(line: str) -> str:  # 接口都不行、退回读网页跳转时也一样
            if line == "ghfast":
                return "V1.3"
            late()
            return "V1.4" if line == other else ""
        for other in (appupdate.DIRECT, "ghproxy"):
            told.clear()
            with mock.patch.object(appupdate, "_redirect_tag", tag), mock.patch.object(appupdate, "_next", watch):
                self.assertEqual(appupdate._latest_by_redirect("ghfast").tag, "V1.4")

    def test_a_mirror_cannot_block_updates_with_a_made_up_version(self) -> None:
        """镜像抢先报一个不存在的高版本：缺文件的当它没答；文件写得齐的，有直连或用户选的那个镜像的回答就不用它。"""
        api, one, two = self.lines()
        empty = json.dumps({"tag_name": "V99.0", "assets": []}).encode()
        told, took = threading.Event(), appupdate._next

        def watch(answers, until):  # 乱报的那个先答，收下以后别的线路才答
            hit = took(answers, until)
            if hit and hit[0] == "ghfast":
                told.set()
            return hit
        late = lambda: told.wait(10)
        with mock.patch.object(appupdate, "HEAD_START", 0), mock.patch.object(appupdate, "_next", watch):
            for fake in (empty, release_json("V99.0")):
                for good in ({two: release_json("V1.4")}, {api: release_json("V1.4")}):
                    told.clear()
                    self.serve({one: fake, **good}, {"ghproxy": late, appupdate.DIRECT: late})
                    self.assertEqual(appupdate.check("ghproxy").tag, "V1.4")
            told.clear()
            self.serve({one: empty, two: release_json("V1.4")}, {"ghproxy": late})  # 选的就是乱报的那个：缺文件也不耽误用别的
            self.assertEqual(appupdate.check("ghfast").tag, "V1.4")

            def tag(line: str) -> str:  # 退回读网页跳转时也一样
                if line == "ghfast":
                    return "V99.0"
                late()
                if line != honest:
                    raise appupdate.UpdateError("连不上")
                return "V1.4"
            for honest in (appupdate.DIRECT, "ghproxy"):
                told.clear()
                with mock.patch.object(appupdate, "_redirect_tag", tag):
                    self.assertEqual(appupdate._latest_by_redirect("ghproxy").tag, "V1.4")

    def test_missing_files_on_github_itself_are_reported(self) -> None:
        """直连说新版本缺文件就是真缺：照实说，不去问镜像。"""
        api, one, two = self.lines()
        self.serve({api: json.dumps({"tag_name": "V1.4", "assets": []}).encode(), one: release_json("V1.4")})
        with self.assertRaisesRegex(appupdate.UpdateError, "缺少"):
            appupdate.check("ghfast")
        self.assertEqual(self.fetched, [api])

    def test_an_outdated_mirror_does_not_hide_the_new_version(self) -> None:
        """一个镜像说有新版，后答的镜像还是旧的：照样提示有新版。都答完、直连没答 = 用镜像的。"""
        new, order = json.loads(release_json("V1.4")), []

        def ask(lines, _ask, answers):
            order.append(sorted(lines))
            if lines != [appupdate.DIRECT]:
                for hit in (("ghfast", new), ("ghproxy", None)):
                    answers.put(hit)
        with mock.patch.object(appupdate, "HEAD_START", 0), mock.patch.object(appupdate, "DIRECT_GRACE", 0.01), mock.patch.object(appupdate, "_ask", ask):
            self.assertEqual(appupdate.check("ghfast").tag, "V1.4")
        self.assertEqual(order, [["direct"], ["ghfast", "ghproxy"]])

    def test_github_digest_beats_mirror(self) -> None:
        """GitHub 接口给了附件校验值：用它核对，不读镜像的 .sha256；镜像把程序和校验文件一起换了也不替换。"""
        api = appupdate.API.format(repo="someone/zmxy5")
        good = hashlib.sha256(b"new").hexdigest()
        info = json.loads(release_json("V1.4"))
        info["assets"][0]["digest"] = "sha256:" + good.upper()
        self.serve({api: json.dumps(info).encode()})
        rel = appupdate.check("ghfast")
        self.assertEqual(rel.sha256, good)
        pre = appupdate.MIRRORS["ghfast"][1]
        evil = hashlib.sha256(b"evil").hexdigest()
        self.serve({pre + rel.exe_url: b"evil", pre + rel.sha_url: evil.encode()})
        with self.assertRaisesRegex(appupdate.UpdateError, "对不上"):
            appupdate.download(rel, mirror="ghfast")
        self.assertNotIn(pre + rel.sha_url, self.fetched)
        self.assertEqual(self.exe.read_bytes(), b"old")
        self.serve({pre + rel.exe_url: b"new"})
        self.assertEqual(appupdate.download(rel, mirror="ghfast").read_bytes(), b"new")
        for bad in ("", "md5:abc", "sha256:xyz"):
            self.assertEqual(appupdate._digest({"digest": bad}), "")

    def test_a_mirror_cannot_swap_the_program(self) -> None:
        """接口也是镜像答的：它给的校验值、地址都不算数，要有签名才装；没有签名、签的是别的版本或别的文件，都不更新。"""
        api, one, _ = self.lines()
        pre = appupdate.MIRRORS["ghfast"][1]
        info = json.loads(release_json("V1.4"))
        evil, good = hashlib.sha256(b"evil").hexdigest(), hashlib.sha256(b"new").hexdigest()
        info["assets"][0].update(digest="sha256:" + evil, browser_download_url="https://evil.example/ZMXY5.exe", size="很大")
        self.serve({one: json.dumps(info).encode()})
        rel = appupdate.check("ghfast")
        base = "https://github.com/someone/zmxy5/releases/download/V1.4/ZMXY5.exe"
        self.assertEqual((rel.sha256, rel.exe_url, rel.sha_url, rel.size), ("", base, base + ".sha256", 0))
        for signature in (None, b"<html>", sign("V1.3", evil), sign("V1.4", good)):
            with self.subTest(signature=signature):
                self.serve({pre + base: b"evil", pre + base + ".sha256": evil.encode(), **({pre + base + ".sig": signature} if signature else {})})
                with self.assertRaisesRegex(appupdate.UpdateError, "连不上" if signature is None else "签名"):
                    appupdate.download(rel, mirror="ghfast")
                self.assertNotIn(pre + base, self.fetched)  # 没通过就不下载程序
        self.serve({pre + base: b"evil", pre + base + ".sha256": good.encode(), pre + base + ".sig": sign("V1.4", good)})
        with self.assertRaisesRegex(appupdate.UpdateError, "对不上"):  # 签名、校验值是真的，程序是假的
            appupdate.download(rel, mirror="ghfast")
        self.assertEqual([p.name for p in self.exe.parent.iterdir()], [appupdate.EXE])
        self.serve({base: b"new", base + ".sha256": good.encode()})  # 查到以后换成直连再下：文件和校验值都直接来自 GitHub
        self.assertEqual(appupdate.download(rel).read_bytes(), b"new")

    def test_endless_download_stops(self) -> None:
        rel = appupdate.Release("V1.4", "", "https://dl/exe", "https://dl/sha", 0, hashlib.sha256(b"new").hexdigest())
        self.serve({"https://dl/exe": b"x" * 300000})
        with mock.patch.object(appupdate, "MAX_EXE", 100000), self.assertRaisesRegex(appupdate.UpdateError, "大得不正常"):
            appupdate.download(rel)
        self.assertEqual([p.name for p in self.exe.parent.iterdir()], [appupdate.EXE])

    def test_probe(self) -> None:
        """测线路：下到了 / GitHub 回 404（还没发布）= 通；镜像拒绝、超时 = 不通。地址带上镜像前缀。"""
        import urllib.error
        seen: list[str] = []

        def opener(outcome):
            def open_(request, timeout=0):
                seen.append(request.full_url)
                if isinstance(outcome, Exception):
                    raise outcome
                return Resp(b"ab" * 32)
            return lambda: open_
        cases = [(None, (True, True, "")),  # 下到了：有速度
                 (urllib.error.HTTPError("u", 404, "nf", {}, None), (True, False, "还没有发布")),
                 (urllib.error.HTTPError("u", 403, "no", {}, None), (False, False, "HTTP 403")),
                 (TimeoutError("timed out"), (False, False, "超时"))]
        for outcome, want in cases:
            with mock.patch.object(appupdate, "_opener", opener(outcome)):
                r = appupdate.probe("ghproxy")
            self.assertEqual((r.ok, r.speed is not None, r.note), want)
            self.assertGreaterEqual(r.seconds, 0)
        self.assertEqual(seen[0], appupdate.MIRRORS["ghproxy"][1]
                         + "https://github.com/someone/zmxy5/releases/latest/download/ZMXY5.exe")
        self.assertEqual(appupdate.speed_text(5 * 1024), "5 KB/秒")
        self.assertEqual(appupdate.speed_text(3 * 1048576), "3.0 MB/秒")

    def test_cancel_download(self) -> None:
        """下载中取消：停下、删掉没下完的文件、不替换。"""
        rel = appupdate.Release("V1.4", "", "https://dl/exe", "https://dl/sha", 0, hashlib.sha256(b"x" * 300000).hexdigest())
        self.serve({"https://dl/exe": b"x" * 300000})
        cancel = threading.Event()
        with self.assertRaisesRegex(appupdate.UpdateError, "已取消"):
            appupdate.download(rel, lambda d, t: cancel.set(), cancel=cancel)
        self.assertEqual(list(self.exe.parent.glob("*.download")) + list(self.exe.parent.glob("*.new")), [])
        self.assertEqual(self.exe.read_bytes(), b"old")

    def test_download_checks_hash(self) -> None:
        rel = appupdate.Release("V1.4", "", "https://dl/exe", "https://dl/sha", 3)
        good = hashlib.sha256(b"new").hexdigest()
        self.serve({"https://dl/exe": b"new", "https://dl/sha": f"{good}  ZMXY5.exe\n".encode()})
        seen: list[tuple[int, int]] = []
        new = appupdate.download(rel, lambda d, t: seen.append((d, t)))
        self.assertEqual(new.read_bytes(), b"new")
        self.assertEqual(seen[-1], (3, 3))
        self.serve({"https://dl/exe": b"bad", "https://dl/sha": good.encode()})
        with self.assertRaisesRegex(appupdate.UpdateError, "对不上"):
            appupdate.download(rel)
        self.assertFalse(self.exe.with_name(appupdate.EXE + ".download").exists())
        self.serve({"https://dl/exe": b"new", "https://dl/sha": b"<html>"})
        with self.assertRaisesRegex(appupdate.UpdateError, "格式"):
            appupdate.download(rel)

    def test_install_and_cleanup(self) -> None:
        new = self.exe.with_name(appupdate.EXE + ".new")
        new.write_bytes(b"new")
        appupdate.install(new)
        self.assertEqual(self.exe.read_bytes(), b"new")
        old = self.exe.with_name(appupdate.EXE + ".old")
        self.assertEqual(old.read_bytes(), b"old")
        appupdate.cleanup()
        self.assertFalse(old.exists())
        self.assertTrue(self.exe.exists())

    def test_install_restores_on_failure(self) -> None:
        missing = self.exe.with_name(appupdate.EXE + ".new")  # 新文件不在：放不进去 → 换回原来的
        with self.assertRaisesRegex(appupdate.UpdateError, "恢复"):
            appupdate.install(missing)
        self.assertEqual(self.exe.read_bytes(), b"old")


if __name__ == "__main__":
    unittest.main()
