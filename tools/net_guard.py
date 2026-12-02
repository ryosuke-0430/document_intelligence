"""ローカル以外への通信(名前解決・接続)を、試みた時点で記録し、接続は拒否する。
使い方: python tools/net_guard.py <実行するスクリプト> [引数...]
例: python tools/net_guard.py measure/run_oss.py --samples measure/samples --engines docling
終了時に「試みた外部通信」(名前解決・接続先)を表示する。接続は実際には拒否される(ネットワークが使えない状態の再現を兼ねる)。
限界: Pythonの socket 経由の通信のみ。C拡張が独自にソケットを開く場合は検知できない。"""
import errno
import ipaddress
import runpy
import socket
import sys

attempts = {}


def log(kind, target):
    k = f"{kind} {target}"
    attempts[k] = attempts.get(k, 0) + 1


def is_local(host):
    if host in (None, "", "localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


_real_gai = socket.getaddrinfo


def gai(host, *a, **k):
    if not is_local(host if isinstance(host, str) else None):
        log("名前解決", host)
    return _real_gai(host, *a, **k)


_real_connect, _real_connect_ex = socket.socket.connect, socket.socket.connect_ex


def _addr(addr):
    return addr[0] if isinstance(addr, tuple) else addr


def connect(self, addr):
    if self.family in (socket.AF_INET, socket.AF_INET6) and not is_local(_addr(addr)):
        log("接続", f"{addr[0]}:{addr[1]}")
        raise OSError(errno.ENETUNREACH, "blocked by net guard")
    return _real_connect(self, addr)


def connect_ex(self, addr):
    if self.family in (socket.AF_INET, socket.AF_INET6) and not is_local(_addr(addr)):
        log("接続", f"{addr[0]}:{addr[1]}")
        return errno.ENETUNREACH
    return _real_connect_ex(self, addr)


socket.getaddrinfo = gai
socket.socket.connect = connect
socket.socket.connect_ex = connect_ex

target = sys.argv[1]
sys.argv = sys.argv[1:]
try:
    runpy.run_path(target, run_name="__main__")
finally:
    print("NETGUARD 試みた外部通信:", dict(attempts) if attempts else "なし", flush=True)
