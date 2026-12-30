# -*- coding: utf-8 -*-
"""net_util.py —— 强制 IPv4 解析的小补丁（Windows 上部分 CDN 的 AAAA 记录不可达时，
Python 的 urllib 会逐个地址串行等待超时，导致每个请求白等十几到二十秒；curl 有 Happy Eyeballs 所以没事）。
只改本进程的 DNS 解析顺序：优先只用 IPv4，没有 IPv4 记录时再退回原结果。
"""
import socket

_orig_getaddrinfo = socket.getaddrinfo
_installed = False


def force_ipv4():
    global _installed
    if _installed:
        return
    _installed = True

    def _getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        try:
            res = _orig_getaddrinfo(host, port, family, type, proto, flags)
        except socket.gaierror:
            raise
        if family in (0, socket.AF_UNSPEC, socket.AF_INET6):
            v4 = [r for r in res if r[0] == socket.AF_INET]
            if v4:
                return v4
        return res

    socket.getaddrinfo = _getaddrinfo


def restore():
    global _installed
    if _installed:
        socket.getaddrinfo = _orig_getaddrinfo
        _installed = False
