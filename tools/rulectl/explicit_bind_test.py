"""Explicit-bind / connect-redirect probe for NetPickerWfp PoC-3.

Binds locally to an explicit address (not wildcard), then sends one request.
Used to prove that STRICT rules rewrite explicit binds and that
ALE_CONNECT_REDIRECT rewrites source addresses for apps that pin themselves.

Family is auto-detected from the addresses (contains ':' -> IPv6).

Usage:
  python explicit_bind_test.py tcp <bind_ip> <dst_ip> <dst_port>
  python explicit_bind_test.py udp <bind_ip> <dst_ip> <dst_port>
"""

import socket
import sys


def _family(*addrs: str) -> int:
    return socket.AF_INET6 if any(":" in a for a in addrs) else socket.AF_INET


def _parse(addr: str):
    """Split 'fe80::1%14' into ('fe80::1', 14). IPv4 has scope 0."""
    if ":" in addr and "%" in addr:
        ip, _, scope = addr.partition("%")
        return ip, int(scope)
    return addr, 0


def _bind(sock: socket.socket, bind_ip: str) -> None:
    ip, scope = _parse(bind_ip)
    if sock.family == socket.AF_INET6:
        sock.bind((ip, 0, 0, scope))
    else:
        sock.bind((ip, 0))


def _dst(dst_ip: str, dst_port: int):
    ip, scope = _parse(dst_ip)
    return (ip, dst_port, 0, scope) if ":" in ip else (ip, dst_port)


def run_tcp(bind_ip: str, dst_ip: str, dst_port: int) -> int:
    s = socket.socket(_family(bind_ip, dst_ip), socket.SOCK_STREAM)
    try:
        _bind(s, bind_ip)  # explicit bind, never wildcard
        print(f"bound {s.getsockname()}", flush=True)
        s.settimeout(6)
        s.connect(_dst(dst_ip, dst_port))
        print(f"local {s.getsockname()} peer {s.getpeername()}", flush=True)
        s.sendall(b"GET / HTTP/1.0\r\nHost: probe\r\n\r\n")
        data = s.recv(64)
        print(f"CONNECT_OK {data.split(b'\r\n')[0].decode('ascii', 'replace')}", flush=True)
        return 0
    except OSError as e:
        print(f"CONNECT_FAIL {e}", flush=True)
        return 1
    finally:
        s.close()


def run_udp(bind_ip: str, dst_ip: str, dst_port: int) -> int:
    u = socket.socket(_family(bind_ip, dst_ip), socket.SOCK_DGRAM)
    try:
        _bind(u, bind_ip)  # explicit bind, never wildcard
        print(f"bound {u.getsockname()}", flush=True)
        u.settimeout(4)
        u.sendto(b"probe", _dst(dst_ip, dst_port))
        data, peer = u.recvfrom(256)
        print(f"UDP_REPLY {data!r} from {peer}", flush=True)
        return 0
    except OSError as e:
        print(f"UDP_FAIL {e}", flush=True)
        return 1
    finally:
        u.close()


def main(argv: list[str]) -> int:
    if len(argv) != 5 or argv[1].lower() not in ("tcp", "udp"):
        print(__doc__.strip())
        return 2
    proto = argv[1].lower()
    bind_ip, dst_ip, dst_port = argv[2], argv[3], int(argv[4])
    return run_tcp(bind_ip, dst_ip, dst_port) if proto == "tcp" else run_udp(bind_ip, dst_ip, dst_port)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
