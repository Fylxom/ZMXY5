"""导出手机技能、程序更新、狗卡多号轮转。"""

from __future__ import annotations

from typing import Any

from PySide6.QtNetwork import QTcpSocket
from PySide6.QtWidgets import QApplication

from ... import core
from ...checks import whole
from ..running import read_error
from .base import ControlBase, CtlError, command


class ToolCommands(ControlBase):
    # ---- 导出手机技能
    @command("phone")
    def _ctl_phone(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        """设置里的“导出手机技能”：选中的账号（空 = 全部）打成 Open Minis 技能包。设置在主线程复制，写包放后台。
        action=delete（要 yes）：和“删除导出的包”一样，删掉导出过的全部包（换过位置的也删）。"""
        from ... import phonepack
        from .. import phone
        if self._phone_busy():
            raise CtlError("正在导出手机包，等它写完")
        if args.get("action") == "delete":
            there = phone.existing(self.store)
            if not there:
                return {"result": "没有导出过的包要删"}
            if args.get("yes") is not True:
                raise CtlError("要删的包：" + "、".join(map(str, there)) + "\n删了不能撤销：确认后加 --yes 再执行")
            gone, failed = phone.delete_packs(self.store)
            self.store.save()
            text = "已删除：" + ("、".join(map(str, gone)) or "无")
            if failed:
                raise CtlError(text + "\n删不掉（可能正被同步或打开）：" + "；".join(failed))
            return {"result": text}
        names = args.get("accounts") or []
        if not isinstance(names, list):
            raise CtlError("账号格式不对")
        picked = [self.store.label(self._ctl_acc({"account": n})) for n in names]
        try:
            settings, missing = phonepack.pack_settings(self.store, picked)
        except ValueError as exc:
            raise CtlError(str(exc))
        folder = args.get("dir")
        if folder:
            from pathlib import Path
            if not Path(str(folder)).is_dir():
                raise CtlError(f"没有这个文件夹：{folder}")
            self.store.data.setdefault("phone_export", {})["dir"] = str(Path(str(folder)))
            self.store.save()
        target, key = phonepack.pack_target(self.store), ("phone",)
        self._ctl_wait(key, sock)

        def reply(result: Any) -> tuple[str, Any]:
            if isinstance(result, str):
                return "ctl_done", (key, {"error": result})
            note = f"；这些账号解不开密码，手机上登录不了：{'、'.join(missing)}" if missing else ""
            return "ctl_done", (key, {"result": f"已导出 {len(settings['accounts'])} 个账号（{result / 1048576:.1f} MB）：{target}{note}\n"
                                                "包里有明文密码，只传给自己；传完删掉（phone --delete --yes）。"})

        self._phone_write(target, settings, reply)
        return None

    # ---- 程序更新（设置里的“检查更新”）：AI 先 check 看有没有新版、说明给用户，用户同意了再 install
    @command("update")
    def _ctl_update(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        import threading
        from ... import appupdate
        action = args.get("action") or "check"
        cfg = self._update_cfg()
        if action == "mirror":
            want = args.get("mirror")
            if want is not None:
                if want not in appupdate.MIRRORS:
                    raise CtlError("下载线路只有：" + "、".join(f"{k}（{v[0]}）" for k, v in appupdate.MIRRORS.items()))
                cfg["mirror"] = want
                self.store.save()
            now = self._update_mirror()
            return {"result": "下载线路：" + "、".join(f"{'▶' if k == now else ' '}{k}（{v[0]}）" for k, v in appupdate.MIRRORS.items())}
        if action == "cancel":
            if getattr(self, "_update_cancel", None) is None:
                return {"result": "没有在下载"}
            self.cancel_update()
            return {"result": "正在取消下载"}
        if not appupdate.enabled():
            raise CtlError("源码运行没有自动更新（只有打包版能更新）")
        if action == "skip":
            release = self._ctl_release
            if release is None:
                raise CtlError("先 update check 看到新版本再跳过")
            cfg["skip"] = release.tag
            self.store.save()
            return {"result": f"以后自动检查不再提醒 {release.tag}"}
        if action not in ("check", "install"):
            raise CtlError("update 只有 check / install / skip / mirror / cancel")
        if self._update_busy:
            raise CtlError("正在检查或下载更新，等它结束")
        if action == "install" and (self.jobs or self.timer_queue or self.timed_names):
            raise CtlError("有任务正在执行，等它结束后再更新")
        key = ("update",)
        self._ctl_wait(key, sock, event="update_ready")  # 下载好了、装的时候出错：_on_update_ready 处理到一半出错也回错误给它
        self._update_busy = True
        mirror, preview = self._update_mirror(), cfg.get("preview") is True

        def work() -> None:
            try:
                result: Any = appupdate.check(mirror, preview)
            except appupdate.UpdateError as exc:
                result = str(exc)
            except Exception as exc:
                result = f"检查失败：{type(exc).__name__}"
            self.events.put(("ctl_update", (key, action == "install", args.get("restart") is True, result)))

        threading.Thread(target=work, name="ctl-update-check", daemon=True).start()
        return None

    def _on_ctl_update(self, data: tuple) -> None:
        from ... import appupdate
        key, install, restart, result = data
        self._update_busy = False
        if isinstance(result, str):
            self._ctl_notify(key, {"error": result})
            return
        if result is None:
            self._ctl_release = None
            self._ctl_notify(key, {"result": f"已经是最新版本（{appupdate.current_version()}）"})
            return
        self._ctl_release = result
        self._update_status(f"发现新版本 {result.tag}" + ("（预览版）" if result.preview else ""))
        info = {"current": appupdate.current_version(), "tag": result.tag, "preview": result.preview, "notes": result.notes or ""}
        head = f"发现{'预览版' if result.preview else '新版本'} {result.tag}（现在是 {info['current']}）\n\n{info['notes'] or '（没有写更新说明）'}"
        if not install:
            self._ctl_notify(key, {"result": head + "\n\n要更新：update install（加 --restart 下载好后自动重启）", "release": info})
            return
        if self.jobs or self.timer_queue or self.timed_names:
            self._ctl_notify(key, {"error": "有任务正在执行，等它结束后再更新"})
            return
        self._ctl_send(self._ctl_waits.get(key), {"note": head})
        self._ctl_update_restart = restart
        self._ctl_update_step = 0
        self._download_update(result)  # 和设置里点“立即更新”同一条路：进度、取消、装好都走那边；结果在 _ctl_update_ready 回给客户端

    def _ctl_update_progress(self, done: int, total: int) -> None:
        """settings._on_update_progress 调：每下载 10% 回一行进度。"""
        if ("update",) not in self._ctl_waits or not total:
            return
        step = int(done * 10 / total)
        if step > self._ctl_update_step:
            self._ctl_update_step = step
            self._ctl_send(self._ctl_waits[("update",)], {"note": f"已下载 {done / 1048576:.1f} / {total / 1048576:.1f} MB"})

    def _ctl_update_ready(self, release: Any, error: str | None) -> bool:
        """settings._on_update_ready 调：命令行在等就回结果，返回 True = 由这里处理（不弹框）。"""
        from ... import appupdate
        key = ("update",)
        if key not in self._ctl_waits:
            return False
        if error is not None:
            self._ctl_notify(key, {"error": error})
            return True
        if self.jobs or self.timer_queue or self.timed_names or not self._ctl_update_restart:
            self._ctl_notify(key, {"result": f"{release.tag} 已下载好，下次打开程序就是新版本"
                                             + ("（有任务正在执行，没有重启）" if self.jobs or self.timer_queue or self.timed_names else "（用 open 后关掉重开，或下次再开）")})
            return True
        self._ctl_notify(key, {"result": f"{release.tag} 已下载好，正在重启程序"})
        appupdate.restart_after_exit()
        QApplication.instance().setQuitOnLastWindowClosed(True)
        self.close()
        QApplication.instance().quit()
        return True

    # ---- 狗卡多号轮转（活动页“抽取狗卡”的选择框）
    @command("dogpool")
    def _ctl_dogpool(self, args: dict[str, Any], sock: QTcpSocket) -> dict[str, Any] | None:
        from ...dog_pool_dialog import NOTE, progress
        from ...tasks.events import dog_pool
        action = args.get("action") or "show"
        if action == "set":
            rows = args.get("members") or []
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise CtlError("参加的号要写成 账号:存档[:hub] …")
            members = [{"user": self._ctl_acc(row).get("username", ""), "slot": self._ctl_slot(row), "hub": row.get("hub") is True} for row in rows]
            error = dog_pool.set_members(self.store.dog_pool(), members, {a.get("username"): self.store.label(a) for a in self.store.accounts})
            if error:  # 规则和选择框是同一份（dog_pool.set_members）
                raise CtlError(error + ("（只抽自己：dogpool clear）" if len(members) == 1 else ""))
            self.store.save()
            self.refresh_summaries()
        elif action == "clear":
            self.store.dog_pool()["members"] = []
            self.store.save()
            self.refresh_summaries()
        elif action in ("cards", "export"):
            return self._ctl_dog_hub(args, sock, action)
        elif action != "show":
            raise CtlError("dogpool 只有 show / set / clear / cards / export")
        record, broken = dog_pool.peek_record()
        status = record.get("status") if isinstance(record.get("status"), dict) else {}
        names = {a.get("username"): self.store.label(a) for a in self.store.accounts}
        members = dog_pool.members_of(self.store.data.get("dog_pool"))
        lines = [f"{'[集卡] ' if m['hub'] else ''}{names.get(m['user'], m['user'])} 存档 {m['slot']}：{progress(status.get(dog_pool.key_of(m['user'], m['slot'])))}"
                 for m in members] or ["没有号参加：各号只抽自己"]
        if len(members) > 1 and not any(m["hub"] for m in members):
            lines.append("没选集卡号：多余的卡留在各号手里")
        codes, failed, unknown = (record.get(k) or [] for k in ("codes", "failed", "unknown"))
        lines += [broken] if broken else []
        lines += [f"有 {len(codes)} 个兑换码还没兑换完，下一轮先处理"] if codes else []
        lines += [f"{len(failed)} 个兑换码兑换失败（记在 dog_pool.json）"] if failed else []
        lines += [f"{len(unknown)} 次赠送 / 兑换结果不明，请到游戏里核对"] if unknown else []
        return {"result": "\n".join(lines), "note": "规则：" + NOTE.replace("\n", "")} if action == "show" else {"result": "已保存\n" + "\n".join(lines)}

    def _ctl_dog_hub(self, args: dict[str, Any], sock: QTcpSocket, action: str) -> None:
        """集卡号：cards = 登录读各种卡几张、能导出几张；export = 按 {种类或卡名: 张数} 生成兑换码（卡会从集卡号扣掉，要 --yes）。"""
        from ...tasks.events import dog_pool
        hub = next((m for m in dog_pool.members_of(self.store.data.get("dog_pool")) if m["hub"]), None)
        if hub is None:
            raise CtlError("还没选集卡号（dogpool set 账号:存档:hub …）")
        acc = next((a for a in self.store.accounts if a.get("username") == hub["user"]), None)
        if acc is None:
            raise CtlError("账号列表里没有这个集卡号")
        want = args.get("want") or {}
        if action == "export" and (not isinstance(want, dict) or not want or args.get("yes") is not True):
            raise CtlError("导出要写 种类或卡名=张数，确认后加 --yes（码给出去卡就从集卡号扣掉了）")
        user, slot = hub["user"], hub["slot"]
        account = self._ctl_reader(acc, slot)
        name = self.store.slot_name(self.store.label(acc), slot)
        key = ("dogpool", user)
        self._ctl_wait(key, sock)

        def show(rows: list) -> str:
            return "\n".join(f"{r['name']}（{r['kind']}）{r['cards']} 张" + ("" if r["active"] else "，没激活不能导出") for r in rows)

        def work() -> None:
            spec = dog_pool.export_spec()
            try:
                with core.login_lock(user), core.Session(account.config, on_cookie=account.on_cookie) as session:
                    session.bind(spec)
                    m = dog_pool.export_member(session, user, slot, name)
                    if action == "cards":
                        obj = {"result": f"{name} 的狗卡：\n" + show(dog_pool.export_rows(m))}
                    else:
                        by_name = {m.names[k]: k for k in m.ids}
                        plan = {by_name.get(k, k): v for k, v in want.items()}
                        bad = [k for k in plan if k not in m.ids or not whole(plan[k], 1)]
                        if bad:
                            obj = {"error": "认不出的种类或张数不对：" + "、".join(map(str, bad))}
                        else:
                            codes, error = dog_pool.export_codes(m, plan, now=lambda: session.now)
                            text = "\n".join(f"{card}\t{code}" for card, code in codes) or "一个码都没拿到"
                            obj = {"result": f"兑换码（{len(codes)} 个，也记在账本里）：\n{text}" + (f"\n停下了：{error}" if error else ""),
                                   "codes": [list(c) for c in codes]}
            except Exception as exc:
                obj = {"error": f"登录失败：{read_error(exc)}"}
            self.events.put(("ctl_done", (key, obj)))

        self._spawn(work, {user})
        return None
