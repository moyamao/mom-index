"""Outbound model policy for locally imported private messages."""
import ipaddress
import os
from urllib.parse import urlsplit

from runtime_config import ini_get_bool


def cloud_allowed(platform):
    if str(platform).strip().lower() != "wechat":
        return True
    value = os.environ.get("MOM_INDEX_WECHAT_ALLOW_CLOUD")
    if value is not None:
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return ini_get_bool("wechat", "allow_cloud_analysis", False)


class PrivateEndpointError(ValueError):
    pass


def request_options(platform, base_url, *, local_only=False):
    if not local_only and cloud_allowed(platform):
        return {}
    endpoint = urlsplit(base_url)
    host = endpoint.hostname or ""
    if host != "localhost":
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
    else:
        local = True
    if not local or endpoint.scheme not in {"http", "https"}:
        if local_only:
            raise PrivateEndpointError("生产分析仅允许 Mac mini 本机模型，请检查本机服务配置和 QWEN_BASE_URL")
        raise PrivateEndpointError("微信正文仅允许发送到本机模型；未外发")
    return {"allow_redirects": False, "proxies": {"http": "", "https": "", "all": ""}}
