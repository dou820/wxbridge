# -*- coding: utf-8 -*-
"""微信群 ⇄ CowAgent 桥接

读消息：直接解密微信本地数据库（wechatauto-replica 的 WeChatDB.Listener），不注入微信进程。
发消息：UI 自动化（WeChatGUI，UIA 优先 / OCR 兜底）。

用法：
  python bridge.py --list            列出所有群（名字 + chatroom id）
  python bridge.py --add 群名         把某个群加入监听列表（写进 bridge_config.json）
  python bridge.py --remove 群名
  python bridge.py --test "你好"      只测 CowAgent 接口，不碰微信
  python bridge.py                   启动桥接（Ctrl+C 停止）

触发规则：群里某条文本消息去掉发送者前缀后，命中 triggers 里任一前缀（忽略大小写）
或包含 @<我的昵称>，就把正文交给 CowAgent，答复发回同一个群。
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

os.system("chcp 65001 >nul 2>&1")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "bridge_config.json")
LOG_PATH = os.path.join(HERE, "bridge.log")

DEFAULTS = {
    "cow_base": "http://127.0.0.1:9899",
    "cow_token": "",
    "cow_model": "",
    "groups": [],                 # [{"name": "群名", "id": "123@chatroom"}]
    "triggers": ["/ai", "ai:", "@我"],   # "@我" 会在启动时替换成 @<我的微信昵称>
    "reply_at_sender": True,      # 回复时 @ 提问的人
    "request_timeout": 300,
    "max_reply_chars": 1200,
    "context_header": True,       # 给 CowAgent 加上「来自哪个群、谁问的」一行
}


# --------------------------------------------------------------------------- 日志
def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# --------------------------------------------------------------------------- 配置
def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            cfg.update(json.load(f))
    token_file = os.path.join(HERE, "..", "test", "wxbridge", "cow_api_token.txt")
    if not cfg.get("cow_token") and os.path.exists(token_file):
        cfg["cow_token"] = open(token_file, encoding="utf-8").read().strip()
    return cfg


def save_config(cfg: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------------- 工具
def split_sender_prefix(content: str, sender_username: str) -> str:
    """群消息正文形如 'wxid_xxx:\\n真正的文本'。"""
    if not content:
        return ""
    for sep in (sender_username + ":\n", sender_username + ":"):
        if content.startswith(sep):
            return content[len(sep):].lstrip("\n")
    # 兜底：开头是 wxid_…:\n 这种形状就切掉第一行
    m = re.match(r"^[A-Za-z0-9_\-]{5,}:\n", content)
    if m:
        return content[m.end():]
    return content


# 出现这些词时切回 Agent 模式（允许查资料/算数/记忆/定时），否则快速直答。
TOOL_HINTS = re.compile(
    r"查|搜|搜索|天气|新闻|几点|时间|日期|算|计算|打开|执行|运行|文件|"
    r"记忆|记得|提醒|定时|生成|画|图片|网页|网址|下载|翻译|股票|汇率|"
    r"路线|导航|看一下|搜一下|百度|谷歌|浏览器"
)


ANALYSIS_HINTS = re.compile(
    r"群聊分析|分析群聊|分析.*群|总结.*群|群里.*(聊|说|讨论|聊了)|"
    r"刚才.*(聊|说)|回顾.*群|聊了什么|谁.*说过|群里.*总结"
)


def is_analysis(text: str) -> bool:
    return bool(ANALYSIS_HINTS.search(text or ""))


def build_transcript(db, group_id: str, limit: int = 160, budget: int = 8000) -> list:
    """把群里最近消息整理成可读记录（时间正序，昵称代替 wxid）。"""
    try:
        nicks = db.nickname_map()
    except Exception:
        nicks = {}
    rows = list(reversed(db.get_messages(group_id, limit=limit)))
    lines = []
    for m in rows:
        if str(m.get("type") or "") != "文本":
            continue
        sender = str(m.get("sender_username") or "")
        raw = m.get("content") or ""
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        body = split_sender_prefix(raw, sender).replace("\n", " ").strip()
        if not body:
            continue
        who = nicks.get(sender) or sender
        ts = time.strftime("%H:%M", time.localtime(m.get("create_time") or 0))
        lines.append(f"[{ts}] {who}: {body[:250]}")
    # 从最新往回留，保证预算内是最近的消息
    out, size = [], 0
    for line in reversed(lines):
        size += len(line) + 1
        if size > budget:
            break
        out.append(line)
    return list(reversed(out))


def needs_tools(text: str) -> bool:
    return bool(TOOL_HINTS.search(text or ""))


def apply_mode(cfg: dict, prompt: str, text: str) -> tuple:
    """返回 (prompt, 是否快速直答)。"""
    if not cfg.get("plain_mode", True):
        return prompt, False
    if cfg.get("hybrid_mode", True) and needs_tools(text):
        return ("（本轮允许使用工具，需要查资料或计算时直接用。）\n" + prompt), False
    return ("（纯对话模式：直接回答即可，不要调用任何工具，不要查记忆、不要查时间、"
            "不要执行命令，控制在 3 句话以内。）\n" + prompt), True


def strip_triggers(text: str, triggers: list) -> str:
    low = text.lower()
    for t in triggers:
        if not t:
            continue
        tl = t.lower()
        if low.startswith(tl):
            return text[len(t):].lstrip(" :：，,、\n\u2005\u3000\t\u00a0")
    return text


def is_triggered(text: str, triggers: list) -> bool:
    low = text.lower()
    for t in triggers:
        if t and low.startswith(t.lower()):
            return True
    return False


def chunk_text(text: str, size: int) -> list:
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    out, buf = [], ""
    for line in text.splitlines(True):
        while len(line) > size:
            if buf:
                out.append(buf)
                buf = ""
            out.append(line[:size])
            line = line[size:]
        if len(buf) + len(line) > size:
            out.append(buf)
            buf = line
        else:
            buf += line
    if buf.strip():
        out.append(buf)
    return [c.strip() for c in out if c.strip()]


# --------------------------------------------------------------------------- CowAgent
def ask_cow(cfg: dict, prompt: str, conversation_id: str) -> str:
    base = cfg["cow_base"].rstrip("/")
    payload = {
        "messages": [{"role": "user", "content": prompt}],
        "conversation_id": conversation_id,
    }
    if cfg.get("cow_model"):
        payload["model"] = cfg["cow_model"]
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base + "/v1/chat/completions",
        data=data,
        headers={
            "Authorization": "Bearer " + cfg["cow_token"],
            "Content-Type": "application/json; charset=utf-8",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=cfg["request_timeout"]) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return (body.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""


# --------------------------------------------------------------------------- 主程序
class Bridge:
    def __init__(self, cfg: dict):
        from wechatauto.db import WeChatDB, Listener

        self.cfg = cfg
        self.db = WeChatDB()
        self.self_info = self.db.get_self_info()
        self.self_username = self.self_info.get("username") or ""
        self.self_nick = self.self_info.get("nick_name") or ""

        triggers = []
        for t in cfg.get("triggers") or []:
            triggers.append(self.self_nick and t.replace("@我", "@" + self.self_nick) or t)
        self.triggers = [t for t in dict.fromkeys(triggers) if t]

        self.queue: "queue.Queue[dict]" = queue.Queue()
        self.start_ts = time.time() - 5
        self.seen = set()
        self.group_names = {}
        self.listener = Listener(self.db, interval=1.0)
        self._gui = None
        self._gui_lock = threading.Lock()

    # -- 微信发送 ------------------------------------------------------------
    @property
    def gui(self):
        if self._gui is None:
            from wechatauto.guia import WeChatGUI
            self._gui = WeChatGUI()
        return self._gui

    def send_reply(self, group_id: str, group_name: str, asker_nick: str, text: str) -> None:
        with self._gui_lock:
            where = group_name or group_id
            for part in chunk_text(text, int(self.cfg.get("max_reply_chars") or 1200)):
                r = None
                if self.cfg.get("reply_at_sender") and asker_nick:
                    try:
                        r = self.gui.at_member(asker_nick, part, who=where)
                    except Exception as e:
                        log(f"at_member 异常：{e}")
                        r = None
                if r is None or not r.is_success:
                    r = self.gui.send_msg(part, who=where)
                log(f"回复 {where}: {'成功' if r.is_success else '失败(' + r['message'] + ')'} | {part[:60]}")
                time.sleep(1.0)

    # -- 监听 ----------------------------------------------------------------
    def on_message(self, group: dict):
        group_id, group_name = group["id"], group.get("name") or ""

        def cb(msg: dict, _lst) -> None:
            try:
                if msg.get("create_time", 0) < self.start_ts:
                    return
                if self.cfg.get("ignore_self", False) and str(msg.get("sender_username") or "") == self.self_username:
                    return
                key = (group_id, msg.get("local_id"))
                if key in self.seen:
                    return
                self.seen.add(key)
                if str(msg.get("type") or "") not in ("文本", "Text", "text"):
                    return
                raw = msg.get("content") or ""
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", "replace")
                text = split_sender_prefix(raw, msg.get("sender_username") or "")
                if not is_triggered(text, self.triggers):
                    return
                body = strip_triggers(text, self.triggers)
                if not body.strip():
                    return
                asker = self.db.get_nickname(msg.get("sender_username") or "") or "群友"
                log(f"收到 {group_name} | {asker}: {body[:80]}")
                self.queue.put({"group_id": group_id, "group_name": group_name,
                                "asker": asker, "body": body})
            except Exception:
                log("回调异常：\n" + traceback.format_exc())

        self.listener.add_listener(group_id, cb)

    def worker(self) -> None:
        while True:
            item = self.queue.get()
            if item is None:
                return
            try:
                analyzing = is_analysis(item["body"]) and self.cfg.get("analysis_mode", True)
                cid = f"wxgroup:{item['group_id']}"
                if analyzing:
                    lines = build_transcript(
                        self.db, item["group_id"],
                        limit=int(self.cfg.get("analysis_limit", 160)),
                        budget=int(self.cfg.get("analysis_chars", 8000)),
                    )
                    prompt = (
                        f"（群聊分析：下面是微信群「{item['group_name']}」最近 {len(lines)} 条"
                        f"文本消息，按时间正序。只依据这些记录回答，不要编造没出现过的事情。）\n"
                        + "\n".join(lines)
                        + f"\n\n提问：{item['body']}"
                    )
                    plain = False
                    cid += ":analysis"
                else:
                    if self.cfg.get("context_header"):
                        who = "你自己" if item["asker"] == self.self_nick else item["asker"]
                        prompt = (f"（来自微信群「{item['group_name']}」，提问人：{who}，"
                                  f"当前时间：{time.strftime('%Y-%m-%d %H:%M %A')}。"
                                  f"回答会直接发回群里，请简洁，不要用 Markdown 表格。）\n{item['body']}")
                    else:
                        prompt = item["body"]
                    if self.cfg.get("plain_mode", True):
                        prompt, plain = apply_mode(self.cfg, prompt, item["body"])
                    else:
                        plain = False
                mode = "群聊分析" if analyzing else ("快速直答" if plain else "Agent(工具)")
                log(f"模式：{mode} | {item['body'][:50]}")
                t0 = time.time()
                answer = ask_cow(self.cfg, prompt, cid)
                log(f"CowAgent 用时 {time.time()-t0:.1f}s，回复 {len(answer)} 字")
                if not answer.strip():
                    answer = "（模型没有返回内容）"
                self.send_reply(item["group_id"], item["group_name"], item["asker"], answer)
            except Exception as e:
                log(f"处理失败：{e}\n{traceback.format_exc()}")
            finally:
                self.queue.task_done()

    def run(self) -> None:
        groups = []
        for g in self.cfg.get("groups") or []:
            gid = g.get("id") or ""
            name = g.get("name") or ""
            if not gid and name:
                gid = self.db.group_name_to_id(name) or ""
            if not gid:
                log(f"跳过（找不到群）：{name}")
                continue
            if not name:
                name = self.db.group_id_to_name(gid) or gid
            groups.append({"id": gid, "name": name})
        if not groups:
            log("没有配置任何群。先运行 python bridge.py --list 看群列表，再 --add 群名")
            return
        for g in groups:
            self.group_names[g["id"]] = g["name"]
            self.on_message(g)
            log(f"监听群：{g['name']} ({g['id']})")
        log(f"触发词：{self.triggers}；我自己 = {self.self_nick}")

        threading.Thread(target=self.worker, daemon=True).start()
        self.listener.start()
        log("桥接已启动（Ctrl+C 停止）")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            self.listener.stop()
            self.queue.put(None)
            log("已停止")


# --------------------------------------------------------------------------- CLI
def cmd_list() -> None:
    from wechatauto.db import WeChatDB
    db = WeChatDB()
    print(f"账号：{db.get_self_info().get('nick_name') or db.wxid}")
    groups = db.get_groups()
    cfg = load_config()
    watched = {g.get("id") or g.get("name") for g in cfg.get("groups") or []}
    print(f"共 {len(groups)} 个群：")
    for g in groups:
        gid = g.get("wxid") or g.get("id") or g.get("username") or ""
        name = g.get("name") or g.get("nick_name") or ""
        mark = "*" if (gid in watched or name in watched) else " "
        print(f" {mark} {name}  ({gid})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--add", metavar="群名")
    ap.add_argument("--remove", metavar="群名")
    ap.add_argument("--test", metavar="消息")
    args = ap.parse_args()

    cfg = load_config()

    if args.test:
        t0 = time.time()
        prompt, plain = apply_mode(cfg, args.test, args.test)
        ans = ask_cow(cfg, prompt, "wxbridge-selftest")
        print(f"[{time.time()-t0:.1f}s] 模式={'快速直答' if plain else 'Agent(工具)'} | {ans}")
        return

    if args.list:
        cmd_list()
        return

    if args.add or args.remove:
        from wechatauto.db import WeChatDB
        db = WeChatDB()
        target = (args.add or args.remove).strip()
        gid = db.group_name_to_id(target)
        if not gid:
            hits = [g for g in db.get_groups()
                    if target in (g.get("name") or g.get("nick_name") or "")]
            if len(hits) == 1:
                gid = hits[0].get("wxid") or hits[0].get("id")
                target = hits[0].get("name") or hits[0].get("nick_name") or target
        if not gid:
            print(f"没找到群：{target}（先用 --list 看确切名字）")
            sys.exit(1)
        groups = [g for g in (cfg.get("groups") or []) if (g.get("id") or g.get("name")) != gid]
        if args.add:
            groups.append({"name": target, "id": gid})
        cfg["groups"] = groups
        save_config(cfg)
        print(f"{'已加入' if args.add else '已移除'}：{target} ({gid})")
        return

    Bridge(cfg).run()


if __name__ == "__main__":
    main()
