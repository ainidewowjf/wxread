# main.py 主逻辑：包括字段拼接、模拟请求
import json
import time
import random
import logging
import hashlib
import os
import shlex
import atexit
import requests
import urllib.parse
from push import push
from log_utils import setup_logging
from config import data, headers, cookies, READ_NUM, PUSH_METHOD, book, chapter, convert


# 加密盐及其它默认值
KEY = "3c5c8717f3daf09iop3423zafeqoi"
READ_URL = "https://weread.qq.com/web/book/read"
RENEW_URL = "https://weread.qq.com/web/login/renewal"
FIX_SYNCKEY_URL = "https://weread.qq.com/web/book/chapterInfos"
COOKIE_DATA_VARIANTS = [{"rq": "%2Fweb%2Fbook%2Fread", "ql": False},{"rq": "%2Fweb%2Fbook%2Fread", "ql": True},{"rq": "%2Fweb%2Fbook%2Fread"},]
STATE_FILE = os.getenv("WXREAD_UPDATED_CURL_FILE", "updated_curl.txt")
session = requests.Session()
session.headers.update(headers)
for _k, _v in cookies.items():
    session.cookies.set(_k, _v, domain="weread.qq.com", path="/")
_cookies_dirty = False
# 长跑前已提前刷新并写回时，updated_curl.txt 里是最新 cookie，优先用它，
# 避免拿已被轮换掉的旧 wr_rt 再去刷新。
if os.getenv("WXREAD_REFRESH_ONLY") != "1" and os.path.exists(STATE_FILE):
    try:
        with open(STATE_FILE, encoding="utf-8") as _f:
            _saved = convert(_f.read())[1]
        for _k, _v in _saved.items():
            session.cookies.set(_k, _v, domain="weread.qq.com", path="/")
        _cookies_dirty = True
    except Exception:
        pass
        

def save_updated_curl():
    """把刷新后的全部 cookie 重组为 curl 命令写入文件，供 workflow 写回 Secret。"""
    if not _cookies_dirty:
        return
    cookie_str = "; ".join(f"{c.name}={c.value}" for c in session.cookies)
    if "wr_skey=" not in cookie_str:
        return
    parts = ["curl", shlex.quote(READ_URL)]
    for k, v in headers.items():
        if k.lower() == "cookie":
            continue
        parts += ["-H", shlex.quote(f"{k}: {v}")]
    parts += ["-H", shlex.quote(f"cookie: {cookie_str}")]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        f.write(" ".join(parts))
    logging.info("已保存刷新后的 cookie，等待写回 Secret。")

atexit.register(save_updated_curl)
REQUEST_TIMEOUT = (10, 30)
SYNCKEY_REPAIR_LIMIT = 3
SYNCKEY_REPAIR_DELAY = 5
AUTH_ERROR_CODES = {-2012, -2013}


def encode_data(data):
    """数据编码"""
    return '&'.join(f"{k}={urllib.parse.quote(str(data[k]), safe='')}" for k in sorted(data.keys()))


def cal_hash(input_string):
    """计算哈希值"""
    _7032f5 = 0x15051505
    _cc1055 = _7032f5
    length = len(input_string)
    _19094e = length - 1

    while _19094e > 0:
        _7032f5 = 0x7fffffff & (_7032f5 ^ ord(input_string[_19094e]) << (length - _19094e) % 30)
        _cc1055 = 0x7fffffff & (_cc1055 ^ ord(input_string[_19094e - 1]) << _19094e % 30)
        _19094e -= 2

    return hex(_7032f5 + _cc1055)[2:].lower()

def get_wr_skey():
    """刷新cookie密钥"""
    for cookie_data in COOKIE_DATA_VARIANTS:
        try:
            response = session.post(
                RENEW_URL,
                data=json.dumps(cookie_data, separators=(',', ':')),
                timeout=REQUEST_TIMEOUT,
            )
            
            new_skey = response.cookies.get('wr_skey')
            if new_skey:
                global _cookies_dirty
                _cookies_dirty = True
                save_updated_curl()
                return new_skey
            else:
                continue
        except requests.RequestException as exc:
            logging.warning(f"refresh_cookie 请求失败，payload={cookie_data}，原因：{exc}")
            continue
        
        
    return None

def fix_no_synckey():
    response = session.post(
        FIX_SYNCKEY_URL,
        data=json.dumps({"bookIds":["3300060341"]}, separators=(',', ':')),
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()

refresh_print = setup_logging()

def refresh_cookie(strict=True):
    logging.info("刷新 cookie")
    new_skey = get_wr_skey()
    if new_skey:
        logging.info(f"密钥刷新成功，新密钥：{new_skey[:2]}***")
        logging.info("重新本次阅读。")
        return True

    ERROR_CODE = "无法获取新密钥，当前登录状态可能已失效，终止运行。"
    if strict:
        logging.error(ERROR_CODE)
        push(ERROR_CODE, PUSH_METHOD, is_success=False)
        raise Exception(ERROR_CODE)

    logging.warning("启动时未获取到新密钥，保留现有 cookie 继续尝试阅读。")
    return False

# renewal 失败不等于当前阅读会话已失效；启动时刷新失败也继续尝试阅读。
refresh_cookie(strict=False)
# 只刷新模式：供 workflow 在长跑开始前先刷新并写回 Secret，
# 也可手动触发做短验证，不用等 5 小时才知道写回成没成。
if os.getenv("WXREAD_REFRESH_ONLY") == "1":
    if os.path.exists(STATE_FILE):
        logging.info("只刷新模式：新 cookie 已保存到 %s，等待写回 Secret。", STATE_FILE)
    else:
        logging.warning("只刷新模式：本次未拿到新密钥，没有可写回的 cookie。")
    raise SystemExit(0)
    
index = 1
lastTime = int(time.time()) - 30
synckey_repair_attempts = 0
logging.info(f"一共需要阅读 {READ_NUM} 次。")

while index <= READ_NUM:
    data.pop('s')
    data['b'] = random.choice(book)
    data['c'] = random.choice(chapter)
    thisTime = int(time.time())
    data['ct'] = thisTime
    data['rt'] = thisTime - lastTime
    data['ts'] = int(thisTime * 1000) + random.randint(0, 1000)
    data['rn'] = random.randint(0, 1000)
    data['sg'] = hashlib.sha256(f"{data['ts']}{data['rn']}{KEY}".encode()).hexdigest()
    data['s'] = cal_hash(encode_data(data))

    refresh_print(f"阅读进度: 第 {index}/{READ_NUM} 次，已完成 {(index - 1) * 0.5:.1f} 分钟")
    logging.debug("data: %s", data)
    try:
        response = session.post(
            READ_URL,
            data=json.dumps(data, separators=(',', ':')),
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        ERROR_CODE = f"阅读请求失败：{exc}"
        logging.error(ERROR_CODE)
        push(ERROR_CODE, PUSH_METHOD, is_success=False)
        raise RuntimeError(ERROR_CODE) from exc

    try:
        resData = response.json()
    except ValueError as exc:
        ERROR_CODE = f"read 接口返回非 JSON 响应，HTTP {response.status_code}。"
        logging.error(ERROR_CODE)
        push(ERROR_CODE, PUSH_METHOD, is_success=False)
        raise RuntimeError(ERROR_CODE) from exc

    logging.debug("response: %s", resData)

    if 'succ' in resData:
        if 'synckey' in resData:
            synckey_repair_attempts = 0
            lastTime = thisTime
            index += 1
            time.sleep(30)
            refresh_print(f"阅读进度: 第 {min(index, READ_NUM + 1) - 1}/{READ_NUM} 次，已完成 {(index - 1) * 0.5:.1f} 分钟")
        else:
            synckey_repair_attempts += 1
            if synckey_repair_attempts > SYNCKEY_REPAIR_LIMIT:
                ERROR_CODE = f"连续 {SYNCKEY_REPAIR_LIMIT} 次未恢复 synckey，终止运行。"
                logging.error(ERROR_CODE)
                push(ERROR_CODE, PUSH_METHOD, is_success=False)
                raise RuntimeError(ERROR_CODE)

            logging.warning(
                "无 synckey，尝试修复（%d/%d）...",
                synckey_repair_attempts,
                SYNCKEY_REPAIR_LIMIT,
            )
            try:
                fix_no_synckey()
            except requests.RequestException as exc:
                ERROR_CODE = f"synckey 修复请求失败：{exc}"
                logging.error(ERROR_CODE)
                push(ERROR_CODE, PUSH_METHOD, is_success=False)
                raise RuntimeError(ERROR_CODE) from exc
            time.sleep(SYNCKEY_REPAIR_DELAY)
    else:
        err_code = resData.get('errCode')
        err_msg = resData.get('errMsg')
        logging.warning(
            "read 接口返回异常：HTTP %s，errCode=%s，errMsg=%s",
            response.status_code,
            err_code,
            err_msg,
        )

        if err_code in AUTH_ERROR_CODES:
            logging.warning("检测到登录/鉴权异常，尝试刷新 cookie...")
        else:
            logging.warning("未识别为已知鉴权错误，保留现有刷新流程尝试恢复...")
        refresh_cookie()

logging.info("阅读脚本已完成。")

if PUSH_METHOD not in (None, ''):
    logging.info("开始推送...")
    push(f"微信读书自动阅读完成。\n阅读时长：{(index - 1) * 0.5} 分钟。", PUSH_METHOD, is_success=True)
else:
    logging.info("未配置推送渠道，跳过推送。")
