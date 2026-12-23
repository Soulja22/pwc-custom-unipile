"""Pinned public HTTPS transport for verified callback hosts."""
import http.client
import ipaddress
import socket
import ssl
from urllib.parse import urlsplit

def post(url, body, headers, allowed_host):
    p=urlsplit(url)
    if p.scheme!="https" or not allowed_host or p.hostname!=allowed_host or p.port not in (None,443) or p.username or p.password or p.fragment:
        raise ValueError("Callback not allowed")
    addresses=socket.getaddrinfo(p.hostname,443,type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError("Non-public callback address")
    ip=addresses[0][4][0]
    conn=http.client.HTTPSConnection(p.hostname,443,timeout=5,context=ssl.create_default_context())
    def connect():
        sock=socket.create_connection((ip,443),timeout=5)
        try:
            conn.sock=conn._context.wrap_socket(sock,server_hostname=p.hostname)
        except BaseException:
            sock.close()
            raise
    conn.connect=connect
    try:
        conn.request("POST",p.path or "/"+("?" + p.query if p.query else ""),body=body,headers=headers) if not p.path else conn.request("POST",p.path+("?" + p.query if p.query else ""),body=body,headers=headers)
        response=conn.getresponse()
        data=response.read(8193)
        if len(data)>8192:
            raise ValueError("Callback response too large")
        return response.status,data
    finally:
        conn.close()
