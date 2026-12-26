from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup


class LoginRequired(ValueError):
    pass


class ServiceError(ValueError):
    pass


CARD = "https://card.tsinghua.edu.cn"
SEATS = "https://seat.lib.tsinghua.edu.cn"
LEARN = "https://learn.tsinghua.edu.cn"
SPORTS = "https://www.sports.tsinghua.edu.cn"
DISCOVERY = "https://discover.lib.tsinghua.edu.cn"
LOGIN = "https://id.tsinghua.edu.cn"
ORIGINS = {
    "dining": (CARD,),
    "library": (SEATS,),
    "courses": (LEARN, "https://zhjw.cic.tsinghua.edu.cn"),
    "sports": (SPORTS,),
    "books": (DISCOVERY,),
}


def origin(url):
    parts = urlsplit(str(url))
    return f"{parts.scheme}://{parts.netloc}"


def check_login_page(text):
    if "登录超时" in text[:500] or "请重新登录" in text[:500]:
        raise LoginRequired("学校登录已过期，请重试并完成认证。")
    if "<" in text and BeautifulSoup(text, "html.parser").select_one(
            'input[type="password"], form[action*="login" i], #loginButtonId'):
        raise LoginRequired("学校返回了登录页，请重试并完成认证。")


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

    async def check_request(request):
        if origin(request.url) not in allowed:
            raise ServiceError("查询地址超出当前学校服务的范围。")

    async def check_response(response):
        if response.status_code == 401:
            raise LoginRequired("登录已过期，请重试并完成学校认证。")
        if response.status_code == 403:
            raise LoginRequired("学校拒绝访问（HTTP 403）。重试将重新认证，仍失败时请检查校园网或账号权限。")
        if response.has_redirect_location:
            target = response.url.join(response.headers["location"])
            if origin(target) in {LOGIN, "https://idp.tsinghua.edu.cn"}:
                raise LoginRequired("学校要求重新认证，请重试。")
        if response.is_error:
            raise ServiceError(f"学校服务返回 HTTP {response.status_code}，请检查校园网或登录状态。")

    return httpx.AsyncClient(
        base_url=allowed[0], cookies=service_cookies(allowed, cookies),
        headers={"User-Agent": user_agent, **headers}, timeout=30, follow_redirects=False,
        event_hooks={"request": [check_request], "response": [check_response]},
    )
