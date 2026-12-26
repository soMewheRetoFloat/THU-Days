from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
import re
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
from bs4 import BeautifulSoup


class LoginRequired(ValueError):
    def __init__(self, message, *, webvpn=False):
        super().__init__(message)
        self.webvpn = webvpn


class ServiceError(ValueError):
    pass


CARD = "https://card.tsinghua.edu.cn"
SEATS = "https://seat.lib.tsinghua.edu.cn"
LEARN = "https://learn.tsinghua.edu.cn"
SPORTS = "https://www.sports.tsinghua.edu.cn"
DISCOVERY = "https://discover.lib.tsinghua.edu.cn"
LOGIN = "https://id.tsinghua.edu.cn"
OAUTH = "https://oauth.tsinghua.edu.cn"
WEBVPN = "https://webvpn.tsinghua.edu.cn"
REGISTRAR_HOST = "zhjw.cic.tsinghua.edu.cn"
TSINGHUA_HOST = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.tsinghua\.edu\.cn$")
WEBVPN_PREFIX = re.compile(r"^(/https/[0-9a-fA-F]{32,256})(?:/|$)")
ORIGINS = {
    "dining": (CARD,),
    "library": (SEATS,),
    "courses": (LEARN, f"https://{REGISTRAR_HOST}", OAUTH, WEBVPN),
    "sports": (SPORTS,),
    "books": (DISCOVERY,),
}


def origin(url):
    parts = urlsplit(str(url))
    return f"{parts.scheme}://{parts.netloc}"


def diagnostic_url(url):
    raw = str(url)
    if raw == "about:blank":
        return raw
    parts = urlsplit(raw)
    if not parts.netloc:
        return f"{parts.scheme}:" if parts.scheme else "***"
    host = parts.netloc.rsplit("@", 1)[-1]
    safe_path = "/".join(
        segment.split(";", 1)[0] + ";***" if ";" in segment else segment
        for segment in parts.path.split("/")
    )
    base = f"{parts.scheme}://{host}{safe_path}"
    if not parts.query:
        return base
    safe_keys = {"scheme", "host", "port", "client_id", "response_type", "oauth_login", "module"}
    items = []
    for pair in parts.query.split("&"):
        if not pair:
            continue
        if "=" not in pair:
            items.append("***")
            continue
        key, value = pair.split("=", 1)
        if key in safe_keys:
            items.append(f"{key}={value}")
        elif re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", key):
            items.append(f"{key}=***")
        else:
            items.append("***=***")
    return f"{base}?{'&'.join(items)}" if items else base


def _has_control_chars(text):
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def _has_unsafe_path(path):
    candidate = path
    for _ in range(3):
        if "\\" in candidate or _has_control_chars(candidate):
            return True
        for segment in candidate.split("/"):
            if segment.split(";", 1)[0] in (".", ".."):
                return True
        decoded = unquote(candidate)
        if decoded == candidate:
            return False
        candidate = decoded
    return True


def webvpn_prefix(url):
    raw = str(url)
    if _has_control_chars(raw):
        return None
    parts = urlsplit(raw)
    if f"{parts.scheme}://{parts.netloc}" != WEBVPN or _has_unsafe_path(parts.path):
        return None
    match = WEBVPN_PREFIX.match(parts.path)
    return match.group(1) if match else None


def lbredirect_host(url, allowed_hosts):
    raw = str(url)
    if _has_control_chars(raw):
        return None
    parts = urlsplit(raw)
    if f"{parts.scheme}://{parts.netloc}" != OAUTH or parts.path != "/lb-auth/lbredirect":
        return None
    query = parse_qs(parts.query, keep_blank_values=True)
    if query.get("scheme") != ["https"] or query.get("port") != ["443"]:
        return None
    hosts = query.get("host")
    if not hosts or len(hosts) != 1:
        return None
    if "uri" in query:
        uris = query["uri"]
        if len(uris) != 1:
            return None
        uri = uris[0]
        uri_parts = urlsplit(uri)
        if (not uri.startswith("/") or uri.startswith("//")
                or uri_parts.scheme or uri_parts.netloc or uri_parts.fragment
                or "\\" in uri or _has_control_chars(uri)
                or _has_unsafe_path(uri_parts.path)):
            return None
    host = hosts[0].lower()
    return host if host in allowed_hosts else None


def is_oauth_auth_url(url):
    raw = str(url)
    if _has_control_chars(raw):
        return False
    parts = urlsplit(raw)
    if f"{parts.scheme}://{parts.netloc}" != OAUTH:
        return False
    return parts.path.startswith("/thu-oauth/") and not _has_unsafe_path(parts.path)


def is_webvpn_login_url(url):
    raw = str(url)
    if _has_control_chars(raw):
        return False
    parts = urlsplit(raw)
    return f"{parts.scheme}://{parts.netloc}" == WEBVPN and parts.path == "/login"


def is_webvpn_portal_url(url):
    raw = str(url)
    if _has_control_chars(raw):
        return False
    parts = urlsplit(raw)
    return f"{parts.scheme}://{parts.netloc}" == WEBVPN and parts.path in ("", "/", "/login")


def _async_client(**kwargs):
    try:
        return httpx.AsyncClient(**kwargs)
    except ImportError as error:
        raise ServiceError("当前版本不支持 SOCKS 代理，请检查代理设置。") from error
    except (httpx.InvalidURL, ValueError) as error:
        raise ServiceError("代理设置无效，请检查网络代理配置后重试。") from error


async def resolve_lbredirect_prefix(client, host):
    host = host.lower()
    if not TSINGHUA_HOST.fullmatch(host):
        raise ServiceError("学校 WebVPN 探测地址无效。")
    probe = f"{OAUTH}/lb-auth/lbredirect?scheme=https&host={host}&port=443&uri=/"
    if lbredirect_host(probe, {host}) != host:
        raise ServiceError("学校 WebVPN 探测地址无效。")
    redirect = await client.get(probe, follow_redirects=False)
    if not redirect.has_redirect_location:
        raise ServiceError("无法获取学校 WebVPN 入口，请重试。")
    vpn_target = redirect.url.join(redirect.headers["location"])
    prefix = webvpn_prefix(vpn_target)
    if prefix is None:
        raise ServiceError("学校跳转到了无效的 WebVPN 地址。")
    return prefix


async def needs_webvpn(entry_url, host, *, client=None):
    host = host.lower()
    entry = urlsplit(str(entry_url))
    if not TSINGHUA_HOST.fullmatch(host) or entry.scheme != "https" or entry.netloc.lower() != host:
        raise ServiceError("学校入口地址无效。")

    async def probe(http):
        response = await http.get(str(entry_url), follow_redirects=False)
        if not response.has_redirect_location:
            return False
        target = response.url.join(response.headers["location"])
        return lbredirect_host(target, {host}) == host

    if client is not None:
        return await probe(client)
    async with _async_client(timeout=15, follow_redirects=False) as http:
        return await probe(http)


def check_login_page(text, *, webvpn=False):
    if "登录超时" in text[:500] or "请重新登录" in text[:500]:
        raise LoginRequired("学校登录已过期，请重试并完成认证。", webvpn=webvpn)
    if "<" in text and BeautifulSoup(text, "html.parser").select_one(
            'input[type="password"], form[action*="login" i], #loginButtonId'):
        raise LoginRequired("学校返回了登录页，请重试并完成认证。", webvpn=webvpn)


def service_cookies(origins, cookies):
    hosts = {urlsplit(url).hostname.lower() for url in origins}
    jar = CookieJar(DefaultCookiePolicy(strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain))
    for entry in cookies:
        domain = entry["domain"].lower()
        shared = domain.startswith(".")
        matched = (domain.lstrip(".") in hosts or any(host.endswith(domain) for host in hosts)) if shared else domain in hosts
        if not matched:
            continue
        expiry = entry["expires"]
        jar.set_cookie(Cookie(
            version=0, name=entry["name"], value=entry["value"], port=None, port_specified=False,
            domain=domain, domain_specified=shared, domain_initial_dot=shared,
            path=entry["path"], path_specified=True, secure=entry["secure"],
            expires=int(expiry) if expiry > 0 else None, discard=expiry <= 0,
            comment=None, comment_url=None, rest={"HttpOnly": entry["httpOnly"]},
        ))
    return jar


def service_client(service, cookies, user_agent, headers):
    allowed = ORIGINS[service]
    allowed_webvpn_prefixes = set()

    async def check_request(request):
        req_origin = origin(request.url)
        if req_origin not in allowed:
            raise ServiceError("查询地址超出当前学校服务的范围。")
        if service == "courses":
            if req_origin == OAUTH and lbredirect_host(request.url, {REGISTRAR_HOST}) is None:
                raise ServiceError("查询地址超出当前学校服务的范围。")
            if req_origin == WEBVPN and webvpn_prefix(request.url) not in allowed_webvpn_prefixes:
                raise ServiceError("查询地址超出当前学校服务的范围。")

    async def check_response(response):
        from_webvpn = origin(response.url) in {WEBVPN, OAUTH}
        if response.status_code == 401:
            raise LoginRequired("登录已过期，请重试并完成学校认证。", webvpn=from_webvpn)
        if response.status_code == 403:
            raise LoginRequired("学校拒绝访问（HTTP 403）。重试将重新认证，仍失败时请检查校园网或账号权限。",
                                webvpn=from_webvpn)
        if response.has_redirect_location:
            target = response.url.join(response.headers["location"])
            if origin(target) in {LOGIN, "https://idp.tsinghua.edu.cn"}:
                raise LoginRequired("学校要求重新认证，请重试。", webvpn=from_webvpn)
            if is_webvpn_login_url(target) or is_oauth_auth_url(target):
                raise LoginRequired("WebVPN 登录已过期，请重试并完成认证。", webvpn=True)
        if response.is_error:
            raise ServiceError(f"学校服务返回 HTTP {response.status_code}，请检查校园网或登录状态。")

    client = _async_client(
        base_url=allowed[0], cookies=service_cookies(allowed, cookies),
        headers={"User-Agent": user_agent, **headers}, timeout=30, follow_redirects=False,
        event_hooks={"request": [check_request], "response": [check_response]},
    )
    client._webvpn_prefixes = allowed_webvpn_prefixes
    return client
