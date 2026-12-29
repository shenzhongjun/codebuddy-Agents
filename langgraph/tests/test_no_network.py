"""B7 不联网：把 socket 拦死之后，B1 仍然要能整条跑完。

mock 适配器本身不联网；这个用例防的是"以后有人偷偷加了个 HTTP 调用"。
拦截方式是把 `socket.socket` 换成一构造就抛错的假类，同时挡掉 `getaddrinfo` 与 `create_connection`。
"""

from __future__ import annotations

import socket
import unittest
from pathlib import Path

import _p1_harness as H


class _BlockedSocket:
    def __init__(self, *args, **kwargs):
        raise RuntimeError("测试期禁止联网：socket 被拦")


class NoNetworkCase(unittest.TestCase):
    def test_e2e_without_network(self) -> None:
        original_socket = socket.socket
        original_create = socket.create_connection
        original_resolve = socket.getaddrinfo

        def _boom(*args, **kwargs):
            raise RuntimeError("测试期禁止联网：解析/连接被拦")

        socket.socket = _BlockedSocket  # type: ignore[assignment]
        socket.create_connection = _boom  # type: ignore[assignment]
        socket.getaddrinfo = _boom  # type: ignore[assignment]
        try:
            with H.tmpdir() as tmp:
                base = Path(tmp)
                proj = H.copy_project(base)
                with H.env(**H.standard_env(base)):
                    code, _out, err = H.run_cli([
                        "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
                    ])
                self.assertEqual(code, 0, f"拦掉 socket 之后跑不完：{err}")
                self.assertTrue((proj / "reports" / "工作报告.md").is_file())
        finally:
            socket.socket = original_socket  # type: ignore[assignment]
            socket.create_connection = original_create  # type: ignore[assignment]
            socket.getaddrinfo = original_resolve  # type: ignore[assignment]


if __name__ == "__main__":
    unittest.main()
