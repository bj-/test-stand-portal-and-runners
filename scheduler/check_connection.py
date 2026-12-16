"""Check the locally configured prerequisite before starting a scheduler action."""
import socket
import sys


def main(host, port):
    try:
        with socket.create_connection((host, int(port)), timeout=3):
            return 0
    except (socket.gaierror, TimeoutError, ConnectionError):
        return 75
    except OSError as error:
        import errno
        if error.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN):
            return 75
        return 1


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
