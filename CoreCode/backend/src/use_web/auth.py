"""网页登录：口令校验 + 无状态会话 Cookie。

服务已经开在公网上，训练/评测/删模型/系统设置这些接口不能谁都能调。这里只做
最小的一层：conf.ini `[auth]` 配一个用户名口令，登录后种一个签名 Cookie，
后端对「网页用」的接口一律要求带上它。

会话是**无状态**的：token = `<过期时间戳>.<HMAC 签名>`，签名密钥直接由用户名+
口令派生。所以后端重启不会把人踢下线，而改口令会让所有已发出的会话立刻失效。

两点必须清楚：

* **站点是 http 明文**，口令和 Cookie 在链路上都没加密。这挡的是顺手点进来的
  人，不是能抓包的攻击者。要真防住得上 HTTPS。
* **头显要用的接口全部放行**（见 _PUBLIC_EXACT）。Unity 那边不会带 Cookie，
  要它带就得改五个脚本 + 重打包重装头显应用——采集期间不划算。代价是这些接口
  仍然裸露在公网上（blendshape 上传、会话上传、刺激控制读写、自评、WebRTC 信令）。
  刺激静态文件只放行媒体（图片 / 视频 / 音频），同目录的 CSV / JSON 要登录（见 _MEDIA_EXT）。

本机令牌（规格 v3 B3）：后端每次启动生成一个随机 32 位 hex，写到 CoreCode/backend/runtime/local_token.txt
（runtime/ 不进 git）。请求头 X-Local-Token 与它一致的请求**视同已登录**（任何接口）——给本机脚本
tools/quest.ps1（watch 写会话标注、backup）用，不必把网页口令放进脚本。令牌只在本机文件里，不经任何接口返回；
后端重启即换新令牌。非默认端口（9501 以外，如测试用的临时后端）写 local_token_<端口>.txt，不覆盖正式后端的令牌。

中继令牌（头显内开始走中继，2026-12-04，约定 §2.17）：中继笔记本上没有后端、没有本机令牌，头显内「実験を開始」
原来只在服务器本机可用。中继令牌 = `r1.<过期秒>.<HMAC>`，由登录后的 `POST /api/stimlib/headset/relay_token`
签发（中继笔记本的 quest_mac.mjs 用 M1_USER / M1_PASSWORD 登录后取），推到头显 m1_local_token.txt（APK 不用改：
照旧把文件内容放进 X-Local-Token）。中继网页把它改放进 X-Relay-Token 转给服务器网页，服务器网页只在
/api/stimlib/headset/ 下转发这个头。后端只在 _RELAY_SCOPE 两个接口上认它：能列出被试编号、开始单人会话，别的都不行。
签名密钥 = 持久随机数（runtime/relay_secret.txt）+ 用户名口令：后端重启不失效，改口令全部失效；有效期 RELAY_TTL_S。
"""
import hashlib
import hmac
import logging
import os
import secrets
import time

from .. import config
from .. import settings_store

logger = logging.getLogger(__name__)

COOKIE_NAME = "wfer_session"
SESSION_MAX_AGE = int(config.AUTH_SESSION_DAYS * 86400)
LOCAL_TOKEN_HEADER = "X-Local-Token"
_local_token = {"value": "", "path": None}
RELAY_TOKEN_HEADER = "X-Relay-Token"
RELAY_TTL_S = 24 * 3600
# 中继令牌只在这两个接口上算已登录（头显内开始：读选项、开始单人会话）
_RELAY_SCOPE = frozenset({
    ("GET", "/api/stimlib/headset/start_options"),
    ("POST", "/api/stimlib/headset/start"),
})
_relay_secret = {"value": b""}

# 放行清单：(方法, 路径)。方法要分开写——例如刺激图 GET 是头显在拉图，
# 同一路径的 DELETE 是网页在删图，后者必须拦住。
_PUBLIC_EXACT = frozenset({
    ("GET", "/health"),
    # 头显 Unity 应用（Assets/Scripts/*.cs）用到的全部接口
    ("GET", "/api/stimulus/current"),    # VREmotionSelectionUI：轮询当前刺激图
    ("GET", "/api/stimulus/options"),    # VRStimulusControlPanel：选项表
    ("GET", "/api/stimulus/control"),    # 同上，每秒一次，兼作在线心跳
    ("POST", "/api/stimulus/control"),   # 同上，头显里改参数
    ("GET", "/api/stimulus/images"),     # VRSessionCollector：拉全景图列表
    ("POST", "/api/fea"),                # QuestProFaceCapture：推 70 维 blendshape
    ("POST", "/api/session/start"),      # SessionUploader
    ("POST", "/api/session/ingest"),
    ("POST", "/api/session/stop"),
    ("POST", "/api/affect/selfreport"),  # VREmotionSelectionUI：头显里的情绪自评
    ("GET", "/api/headset/rtc/config"),  # HeadsetViewStreamer：头显侧 WebRTC 信令
    ("GET", "/api/headset/rtc/watch"),
    ("POST", "/api/headset/rtc/offer"),
    ("GET", "/api/headset/rtc/answer"),
    ("GET", "/api/stimlib/playback"),        # StimulusPlayer：轮询播放状态（兼作心跳，故障切换也用它）
    ("POST", "/api/stimlib/playback/status"),  # 同上：每秒回报播放进度、缓存、权限、电量等
    ("POST", "/api/stimlib/rating"),         # 同上：头显里的 SAM 自评（网页的操作员代评也走这里，src=operator）
    ("POST", "/api/stimlib/fea"),            # 同上：逐帧采样、每秒一批的 blendshape
    ("POST", "/api/stimlib/events"),         # 同上：场景 / 模仿片段的事件打点
    # tools/quest.ps1 watch / status 只读头显状态（不含受试者数据）；脚本没设 M1_PASSWORD 时不带 Cookie
    ("GET", "/api/stimlib/playback/headset"),
    # 同上 status 的开始前检查；未登录时路由自己去掉受试者数据（已有会话列表 / subject_reuse），见 app.stimlib_preflight
    ("GET", "/api/stimlib/preflight"),
})

# 前缀放行：登录接口自身。
_PUBLIC_PREFIXES = ("/api/auth/",)

# 刺激静态文件（/api/stimulus/files/ = 整个 Stimulus 目录）只放行头显要下载的媒体本身：
# lib/<pair>/still.jpg|video.mp4、catalog/assets/<素材>、旧面板的 <情绪>/<图>.png。
# 同一目录下的 lib/ratings.csv（受试者评分）、protocol.json、scenes.json、catalog/*.json、
# lib/*/meta.json 不是媒体，要登录才能读（C11）。
_FILES_PREFIX = "/api/stimulus/files/"
_MEDIA_EXT = (".jpg", ".jpeg", ".png", ".webp", ".mp4", ".webm", ".mov", ".m4v", ".wav", ".mp3", ".ogg")


def _conf() -> dict:
    """conf.ini [auth] 的实时值（改完不用重启）。"""
    return settings_store.get_section("auth")


def is_enabled() -> bool:
    """口令留空＝不启用登录，全部接口照旧放行。"""
    return bool(_conf()["password"])


def is_public(method: str, path: str) -> bool:
    if method == "OPTIONS":          # CORS 预检不带 Cookie，拦了没意义
        return True
    if path.startswith(_PUBLIC_PREFIXES):
        return True
    if path.startswith(_FILES_PREFIX):
        return method in ("GET", "HEAD") and path.lower().endswith(_MEDIA_EXT)
    return (method, path) in _PUBLIC_EXACT


def _key() -> bytes:
    c = _conf()
    return hashlib.sha256(f"{c['username']}:{c['password']}".encode("utf-8")).digest()


def _sign(exp: int) -> str:
    return hmac.new(_key(), str(exp).encode("utf-8"), hashlib.sha256).hexdigest()


def issue_token() -> str:
    exp = int(time.time()) + SESSION_MAX_AGE
    return f"{exp}.{_sign(exp)}"


def check_token(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    exp_str, sig = token.split(".", 1)
    try:
        exp = int(exp_str)
    except ValueError:
        return False
    if exp < time.time():
        return False
    return hmac.compare_digest(sig, _sign(exp))


def local_token_path():
    """正式后端（端口 9501）：runtime/local_token.txt；其他端口：runtime/local_token_<端口>.txt。"""
    if config.PORT == 9501:
        return config.LOCAL_TOKEN_PATH
    return config.LOCAL_TOKEN_PATH.with_name(f"local_token_{config.PORT}.txt")


def init_local_token() -> str:
    """后端启动时调用：生成新的本机令牌并原子写进 local_token_path()。写不进只告警（脚本拿不到令牌，网页登录不受影响）。"""
    tok = secrets.token_hex(16)
    _local_token["value"] = tok
    path = local_token_path()
    _local_token["path"] = path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(tok, encoding="ascii")
        os.replace(tmp, path)
    except OSError as e:
        logger.warning("本机令牌写不进 %s：%s（quest.ps1 无法带令牌调接口）", path, e)
    return tok


def check_local_token(value) -> bool:
    """X-Local-Token 是否与本次启动生成的令牌一致（等时比较；没生成过一律 False）。"""
    tok = _local_token["value"]
    if not tok or not value:
        return False
    return hmac.compare_digest(str(value).strip().encode("utf-8"), tok.encode("utf-8"))


def request_authed(request) -> bool:
    """请求视同已登录：会话 Cookie 有效，或带了正确的 X-Local-Token。request 只需有 .cookies / .headers。"""
    if check_token(request.cookies.get(COOKIE_NAME)):
        return True
    return check_local_token(request.headers.get(LOCAL_TOKEN_HEADER))


def _relay_secret_bytes() -> bytes:
    """runtime/relay_secret.txt（没有就生成；写不进时只用本进程内的随机数，后端重启后已发的中继令牌失效）。"""
    if _relay_secret["value"]:
        return _relay_secret["value"]
    path = config.LOCAL_TOKEN_PATH.with_name("relay_secret.txt")
    val = ""
    try:
        val = path.read_text(encoding="ascii").strip()
    except OSError:
        pass
    if len(val) < 32:
        val = secrets.token_hex(32)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(val, encoding="ascii")
            os.replace(tmp, path)
        except OSError as e:
            logger.warning("中继令牌密钥写不进 %s：%s（后端重启后已发的中继令牌失效）", path, e)
    _relay_secret["value"] = val.encode("ascii")
    return _relay_secret["value"]


def _relay_sign(exp: int) -> str:
    c = _conf()
    key = hashlib.sha256(_relay_secret_bytes() + f"|{c['username']}:{c['password']}".encode("utf-8")).digest()
    return hmac.new(key, f"relay:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()


def issue_relay_token() -> dict:
    """签发中继令牌（调用方须已登录）。返回 {token, exp_ms, ttl_s}。"""
    exp = int(time.time()) + RELAY_TTL_S
    return {"token": f"r1.{exp}.{_relay_sign(exp)}", "exp_ms": exp * 1000, "ttl_s": RELAY_TTL_S}


def check_relay_token(value) -> bool:
    v = str(value or "").strip()
    parts = v.split(".")
    if len(parts) != 3 or parts[0] != "r1":
        return False
    try:
        exp = int(parts[1])
    except ValueError:
        return False
    if exp < time.time():
        return False
    return hmac.compare_digest(parts[2].encode("utf-8"), _relay_sign(exp).encode("utf-8"))


def request_relay_authed(method: str, path: str, request) -> bool:
    """头显经中继调 _RELAY_SCOPE 的接口、带了有效的 X-Relay-Token。"""
    if (method, path) not in _RELAY_SCOPE:
        return False
    return check_relay_token(request.headers.get(RELAY_TOKEN_HEADER))


def verify(username, password) -> bool:
    """用户名口令是否正确（等时比较，避免逐字符试探）。"""
    c = _conf()
    ok_user = hmac.compare_digest(
        str(username or "").encode("utf-8"), c["username"].encode("utf-8"))
    ok_pass = hmac.compare_digest(
        str(password or "").encode("utf-8"), c["password"].encode("utf-8"))
    return ok_user and ok_pass
