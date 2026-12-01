from __future__ import annotations

import unittest

from app.proxy import ProxyError, httpx_proxy_url, parse_proxy, telethon_proxy_kwargs


class ParseProxyTests(unittest.TestCase):
    def test_socks5_with_auth(self) -> None:
        proxy = parse_proxy("socks5://user:p%40ss@127.0.0.1:1080")
        assert proxy is not None
        self.assertEqual(proxy.kind, "socks5")
        self.assertEqual(proxy.host, "127.0.0.1")
        self.assertEqual(proxy.port, 1080)
        self.assertEqual(proxy.username, "user")
        self.assertEqual(proxy.password, "p@ss")

    def test_socks5_without_scheme(self) -> None:
        proxy = parse_proxy("127.0.0.1:1080")
        assert proxy is not None
        self.assertEqual(proxy.kind, "socks5")
        self.assertEqual(proxy.port, 1080)

    def test_http(self) -> None:
        proxy = parse_proxy("http://proxy.local:8080")
        assert proxy is not None
        self.assertEqual(proxy.kind, "http")
        self.assertEqual(proxy.host, "proxy.local")

    def test_mtproxy_scheme(self) -> None:
        proxy = parse_proxy("mtproxy://abcdef123456@1.2.3.4:443")
        assert proxy is not None
        self.assertEqual(proxy.kind, "mtproxy")
        self.assertEqual(proxy.secret, "abcdef123456")
        self.assertTrue(proxy.is_mtproxy)

    def test_tg_proxy_link(self) -> None:
        proxy = parse_proxy("tg://proxy?server=1.2.3.4&port=443&secret=abcdef")
        assert proxy is not None
        self.assertEqual(proxy.host, "1.2.3.4")
        self.assertEqual(proxy.port, 443)
        self.assertEqual(proxy.secret, "abcdef")

    def test_empty(self) -> None:
        self.assertIsNone(parse_proxy(""))
        self.assertIsNone(parse_proxy(None))

    def test_bad_scheme(self) -> None:
        with self.assertRaises(ProxyError):
            parse_proxy("ftp://1.2.3.4:21")

    def test_httpx_url_none_for_mtproxy(self) -> None:
        proxy = parse_proxy("mtproxy://secret@1.2.3.4:443")
        self.assertIsNone(httpx_proxy_url(proxy))

    def test_httpx_url_socks(self) -> None:
        proxy = parse_proxy("socks5://user:pass@1.2.3.4:1080")
        self.assertEqual(httpx_proxy_url(proxy), "socks5://user:pass@1.2.3.4:1080")

    def test_telethon_mtproxy_kwargs(self) -> None:
        proxy = parse_proxy("mtproxy://secret@1.2.3.4:443")
        kwargs = telethon_proxy_kwargs(proxy)
        self.assertIn("connection", kwargs)
        self.assertEqual(kwargs["proxy"], ("1.2.3.4", 443, "secret"))

    def test_telethon_socks_kwargs(self) -> None:
        proxy = parse_proxy("socks5://user:pass@1.2.3.4:1080")
        kwargs = telethon_proxy_kwargs(proxy)
        self.assertEqual(kwargs["proxy"]["proxy_type"], "socks5")
        self.assertEqual(kwargs["proxy"]["addr"], "1.2.3.4")


if __name__ == "__main__":
    unittest.main()
