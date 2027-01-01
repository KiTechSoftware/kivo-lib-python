"""RFC 3986 generic absolute URI syntax, without identity normalization."""

import ipaddress
import re

_PATH = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=:@%/-]*\Z")
_QUERY = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=:@%/?-]*\Z")
_USER = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=:%-]*\Z")
_HOST = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=%-]*\Z")
_FUTURE = re.compile(r"v[0-9a-f]+\.[a-z0-9._~!$&'()*+,;=:-]+\Z", re.I)


def valid_uri(s):
    if not isinstance(s, str) or not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", s):
        return False
    if re.search(r"%(?![0-9a-fA-F]{2})", s):
        return False
    rest = s.split(":", 1)[1]
    rest, sep, fragment = rest.partition("#")
    if sep and not _QUERY.fullmatch(fragment):
        return False
    rest, sep, query = rest.partition("?")
    if sep and not _QUERY.fullmatch(query):
        return False
    if rest.startswith("//"):
        authority, _, rest = rest[2:].partition("/")
        if "@" in authority:
            user, authority = authority.split("@", 1)
            if not _USER.fullmatch(user):
                return False
        if authority.startswith("["):
            host, close, port = authority[1:].partition("]")
            if not close or (port and not re.fullmatch(r":[0-9]*", port)):
                return False
            if not _FUTURE.fullmatch(host):
                try:
                    if "%" in host:
                        return False
                    ipaddress.IPv6Address(host)
                except ValueError:
                    return False
        else:
            host, sep, port = authority.partition(":")
            if not _HOST.fullmatch(host) or (sep and not re.fullmatch(r"[0-9]*", port)):
                return False
    return bool(_PATH.fullmatch(rest))
