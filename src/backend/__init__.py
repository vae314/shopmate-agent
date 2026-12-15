"""后台适配器工厂：local 读本地 SQLite，http 调 mock/真实后台服务。"""
from .. import settings
from .base import OrderBackend
from .local import LocalBackend, seed


def get_backend(kind: str = "") -> OrderBackend:
    kind = (kind or settings.BACKEND).lower()
    if kind == "http":
        from .http import HttpBackend

        return HttpBackend()
    return LocalBackend()


__all__ = ["OrderBackend", "LocalBackend", "get_backend", "seed"]
