# -*- coding: utf-8 -*-
"""桥接自检：不发微信消息也没关系，这里只发给自己（文件传输助手）。"""
import os, sys, time
os.system("chcp 65001 >nul 2>&1")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

from wechatauto.guia import WeChatGUI
from wechatauto.db import WeChatDB

db = WeChatDB()
info = db.get_self_info()
print("account:", info.get("nick_name") or info.get("username"))

wx = WeChatGUI()
r = wx.send_msg("wxbridge 自检：这条是机器人桥接发的", who="文件传输助手", verify=True)
print("send ok=", r.is_success, "|", r["message"])
if r.get("data"):
    print("data:", r["data"])

time.sleep(2)
hits = db.search_contact("文件传输助手")
if hits:
    msgs = db.get_messages(hits[0]["username"], limit=3)
    for m in reversed(msgs):
        print(f"  [{time.strftime('%H:%M:%S', time.localtime(m['create_time']))}] "
              f"{'我' if m.get('sender_id') == 2 else '对方'} {m.get('content','')[:60]}")
