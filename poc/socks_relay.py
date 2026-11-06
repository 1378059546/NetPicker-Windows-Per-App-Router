#!/usr/bin/env python3
"""PoC: local SOCKS5 relay that force-binds upstream sockets to a source IP.

Launch Chromium with --proxy-server="socks5://127.0.0.1:<port>" so all its TCP
traffic enters this relay; each upstream socket is explicitly bound to
--source-ip before connect(), forcing egress through that NIC.
Stdlib only, single-threaded selectors event loop, no auth, CONNECT only.
"""
import argparse
import selectors
import socket

# conn states
ST_GREET = 0        # expect method-negotiation greeting
ST_REQ = 1          # expect CONNECT request
ST_CONNECTING = 2   # upstream connect in progress
ST_RELAY = 3        # bidirectional relay


class Conn:
    def __init__(self, sock, source_ip, verbose):
        self.sock = sock          # client side
        self.up = None            # upstream side
        self.state = ST_GREET
        self.source_ip = source_ip
        self.verbose = verbose
        self.target = ""
        self.ok = False
        self.c2u = b""            # pending client -> upstream
        self.u2c = b""            # pending upstream -> client
        self.client_eof = False
        self.up_eof = False
        self.src_addr = None
        self.dst_addr = None

    def log(self, msg):
        if self.verbose:
            print(msg, flush=True)


def parse_request(data):
    """Parse SOCKS5 CONNECT request. Returns (target_str, host, port, errcode)."""
    atyp = data[3]
    if atyp == 0x01:                              # IPv4
        if len(data) < 10:
            return None, None, None, 0x01
        host = socket.inet_ntop(socket.AF_INET, data[4:8])
        port = int.from_bytes(data[8:10], "big")
    elif atyp == 0x03:                            # domain
        n = data[4]
        if len(data) < 5 + n + 2:
            return None, None, None, 0x01
        host = data[5:5 + n].decode("ascii", errors="replace")
        port = int.from_bytes(data[5 + n:7 + n], "big")
    elif atyp == 0x04:                            # IPv6 not supported
        return None, None, None, 0x08
    else:
        return None, None, None, 0x08
    return f"{host}:{port}", host, port, 0x00


def error_reply(code):
    return b"\x05" + bytes([code]) + b"\x00\x01" + b"\x00" * 6


class Relay:
    def __init__(self, sel, source_ip, verbose):
        self.sel = sel
        self.source_ip = source_ip
        self.verbose = verbose
        self.n_conn = 0
        self.n_ok = 0
        self.n_fail = 0

    def update(self, c):
        """Recompute event subscription for both sockets of a connection."""
        if c.sock is None:
            return  # already closed
        try:
            if c.state == ST_RELAY:
                cev = 0 if c.client_eof else selectors.EVENT_READ
                if c.u2c:
                    cev |= selectors.EVENT_WRITE
                self.sel.modify(c.sock, cev, ("client", c))
                if c.up is not None:
                    uev = 0 if c.up_eof else selectors.EVENT_READ
                    if c.c2u:
                        uev |= selectors.EVENT_WRITE
                    self.sel.modify(c.up, uev, ("upstream", c))
            elif c.state == ST_CONNECTING:
                # client must wait for the success reply; ignore its input
                self.sel.modify(c.sock, selectors.EVENT_READ, ("client", c))
                self.sel.modify(c.up, selectors.EVENT_WRITE, ("upstream", c))
            else:  # handshake: read from client, flush pending reply if any
                ev = selectors.EVENT_READ
                if c.u2c:
                    ev |= selectors.EVENT_WRITE
                self.sel.modify(c.sock, ev, ("client", c))
        except (OSError, ValueError):
            self.close(c)

    def close(self, c):
        for s in (c.sock, c.up):
            if s is None:
                continue
            try:
                self.sel.unregister(s)
            except (KeyError, ValueError):
                pass
            try:
                s.close()
            except OSError:
                pass
        c.sock = c.up = None
        local = c.src_addr if c.src_addr else "-"
        print(f"CONN target={c.target} success={c.ok} upstream_local={local} "
              f"upstream_remote={c.dst_addr}", flush=True)

    def send_error(self, c, code):
        c.log(f"CONNECT {c.target or '?'} DENIED code={code}")
        self.n_fail += 1
        self.send_client(c, error_reply(code))
        c.state = ST_RELAY  # allow reply flush via normal path
        c.up_eof = True     # after reply flushed, half-close then close
        c.client_eof = True
        self.update(c)

    def accept(self, listener):
        try:
            s, _ = listener.accept()
        except OSError:
            return
        s.setblocking(False)
        c = Conn(s, self.source_ip, self.verbose)
        self.sel.register(s, selectors.EVENT_READ, ("client", c))

    # ---- data pump helpers -------------------------------------------
    def send_client(self, c, data):
        c.u2c += data

    def flush_client(self, c):
        if c.u2c and c.sock is not None:
            try:
                n = c.sock.send(c.u2c)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                self.close(c)
                return
            c.u2c = c.u2c[n:]
        if not c.u2c and c.up_eof and not c.client_eof and c.sock is not None:
            try:
                c.sock.shutdown(socket.SHUT_WR)
            except OSError:
                self.close(c)
                return
            c.client_eof = True
        self.maybe_finish(c)

    def flush_upstream(self, c):
        if c.c2u and c.up is not None:
            try:
                n = c.up.send(c.c2u)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                self.close(c)
                return
            c.c2u = c.c2u[n:]
        if not c.c2u and c.client_eof and not c.up_eof and c.up is not None:
            try:
                c.up.shutdown(socket.SHUT_WR)
            except OSError:
                self.close(c)
                return
            c.up_eof = True
        self.maybe_finish(c)

    def maybe_finish(self, c):
        if c.client_eof and c.up_eof and not c.u2c and not c.c2u:
            self.close(c)
        else:
            self.update(c)

    # ---- event handlers ----------------------------------------------
    def on_client(self, c, writable):
        if c.sock is None:
            return  # already closed via a stale event from the same select()
        if c.state == ST_CONNECTING:
            return  # wait for upstream connect result first
        if writable:
            self.flush_client(c)
            return
        try:
            data = c.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self.close(c)
            return
        if not data:
            c.client_eof = True
            if c.state == ST_RELAY:
                if not c.c2u and c.up is not None and not c.up_eof:
                    try:
                        c.up.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    c.up_eof = True
                self.maybe_finish(c)
            else:
                self.close(c)
            return
        if c.state == ST_GREET:
            if len(data) >= 2 and data[0] == 5:
                self.send_client(c, b"\x05\x00")
                c.state = ST_REQ
                self.update(c)
            else:
                self.close(c)
            return
        if c.state == ST_REQ:
            if len(data) < 4 or data[0] != 5 or data[1] != 0x01:
                self.send_error(c, 0x07 if data[:1] == b"\x05" else 0x01)
                return
            target, host, port, err = parse_request(data)
            if err:
                self.send_error(c, err)
                return
            c.target = target
            c.log(f"CONNECT {target}")
            try:
                infos = socket.getaddrinfo(host, port, socket.AF_INET,
                                           socket.SOCK_STREAM)
                dest = infos[0][4]
                up = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                up.setblocking(False)
                up.bind((self.source_ip, 0))      # <<< force egress NIC
                up.connect_ex(dest)
            except (OSError, UnicodeError) as e:
                c.log(f"CONNECT {target} FAILED: {e}")
                self.send_error(c, 0x01)
                return
            c.up = up
            self.sel.register(up, selectors.EVENT_WRITE, ("upstream", c))
            c.state = ST_CONNECTING
            self.n_conn += 1
            self.update(c)
            return
        if c.state == ST_RELAY:
            c.c2u += data
            self.update(c)

    def on_upstream(self, c, writable):
        if c.up is None:
            return  # already closed via a stale event from the same select()
        if c.state == ST_CONNECTING:
            err = c.up.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if err != 0:
                c.log(f"CONNECT {c.target} FAILED errno={err}")
                self.send_error(c, 0x01)
                return
            c.ok = True
            self.n_ok += 1
            try:
                c.src_addr = c.up.getsockname()[0]
                c.dst_addr = "%s:%d" % c.up.getpeername()[:2]
            except OSError:
                c.src_addr, c.dst_addr = "?", "?"
            c.log(f"CONNECT {c.target} OK local={c.src_addr} "
                  f"remote={c.dst_addr}")
            self.send_client(c, b"\x05\x00\x00\x01" + b"\x00" * 6)  # success
            c.state = ST_RELAY
            self.update(c)
            return
        if writable:
            self.flush_upstream(c)
            return
        try:
            data = c.up.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self.close(c)
            return
        if not data:
            c.up_eof = True
            if not c.u2c and c.sock is not None and not c.client_eof:
                try:
                    c.sock.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                c.client_eof = True
            self.maybe_finish(c)
            return
        c.u2c += data
        self.update(c)

    def run(self, listener):
        sel = self.sel
        sel.register(listener, selectors.EVENT_READ, ("listener", None))
        while True:
            for key, _ in sel.select(timeout=1.0):
                kind, c = key.data
                if kind == "listener":
                    self.accept(listener)
                elif kind == "client":
                    if c.sock is None:
                        continue
                    self.on_client(c, bool(key.events & selectors.EVENT_WRITE))
                else:
                    if c.up is None:
                        continue
                    self.on_upstream(c, bool(key.events & selectors.EVENT_WRITE))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source-ip", required=True,
                    help="local IP to bind upstream sockets to")
    ap.add_argument("--port", type=int, default=0,
                    help="listen port (0 = random)")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", args.port))
    listener.listen(64)
    listener.setblocking(False)
    port = listener.getsockname()[1]
    print(f"LISTENING {port}", flush=True)

    sel = selectors.DefaultSelector()
    Relay(sel, args.source_ip, args.verbose).run(listener)


if __name__ == "__main__":
    main()
