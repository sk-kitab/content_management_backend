"""Local resolver cannot resolve the Neon host after the reboot; resolve it via 8.8.8.8 inside this process only."""
import socket, subprocess
_orig = socket.getaddrinfo
_cache = {}
def _patched(host, *a, **k):
    if isinstance(host, str) and host.endswith(".neon.tech") and host not in _cache:
        try:
            return _orig(host, *a, **k)
        except socket.gaierror:
            out = subprocess.run(["dig", "+short", "@8.8.8.8", host, "A"], capture_output=True, text=True).stdout.split()
            ips = [x for x in out if x.replace(".", "").isdigit()]
            if ips: _cache[host] = ips[0]
    if host in _cache:
        host = _cache[host]
    return _orig(host, *a, **k)
socket.getaddrinfo = _patched
